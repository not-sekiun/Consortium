import json
import re
import uuid
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from itertools import batched
from typing import cast

from pydantic import JsonValue
from sqlalchemy import delete, func, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import undefer
from sqlalchemy.orm.attributes import flag_modified

from consortium.api.models.credential_models import CredentialSort
from consortium.api.models.enums import CredentialStatus, CredentialType
from consortium.framework._core.utils import utc_now
from consortium.framework.objects.credential_objects import (
    Credential,
    CredentialAgentReference,
    CredentialSecret,
    CredentialSighting,
)
from consortium.server.database.collection_queries import filter_sort_and_page
from consortium.server.database.database_models import (
    CredentialDBModel,
    CredentialSightingDBModel,
)
from consortium.server.database.sessions import BaseDatabase
from consortium.server.exceptions.infrastructure_exceptions.database_exceptions import (
    DatabaseIntegrityError,
)


# UTF-8 has no encoding for an unpaired surrogate, so one stored in a metadata column
# would make every later read of the row fail. Replace them, matching
# `TasksDatabase._encodable`.
def _encodable(value: object) -> object:
    if isinstance(value, str):
        return re.sub(r"[\ud800-\udfff]", "\ufffd", value)
    if isinstance(value, dict):
        return {_encodable(key): _encodable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_encodable(item) for item in value]
    return value


# PostgreSQL also refuses a NUL byte in a text column. The secret itself is rejected at
# service validation, but free-form metadata is sanitized here.
def _storable_text(text: str | None) -> str | None:
    if text is None:
        return None
    sanitized = _encodable(text)
    assert isinstance(sanitized, str)
    return sanitized.replace("\x00", "\ufffd")


def _storable_data(value: Mapping[str, JsonValue]) -> dict[str, JsonValue]:
    return cast("dict[str, JsonValue]", _encodable(dict(value)))


def _json_key(value: object) -> str:
    # A stable serialization for equality, so a JSON type change Python treats as equal
    # (1 vs True, 0 vs False) is still detected as a change.
    return json.dumps(value, sort_keys=True, default=str)


@dataclass(frozen=True, slots=True)
class CredentialWrite:
    """A fully validated and normalized credential ready to be stored.

    The credentials service builds these from caller input so the database only deals in
    already-normalized values. `secret` is redacted from `repr` so a batch printed in a
    traceback never leaks a secret.
    """

    realm: str | None
    username: str | None
    secret_type: CredentialType
    secret: str = field(repr=False)
    secret_hash: str
    secret_length: int
    status: CredentialStatus
    description: str
    tags: tuple[str, ...]
    credential_data: dict[str, JsonValue]
    agent: CredentialAgentReference | None
    task_id: uuid.UUID | None
    artifact_id: uuid.UUID | None
    host: str | None
    origin: str

    @property
    def has_provenance(self) -> bool:
        """Whether this write names a source worth recording as a sighting."""
        return (
            self.agent is not None
            or self.task_id is not None
            or self.artifact_id is not None
            or self.host is not None
            or self.origin != ""
        )

    def __repr__(self) -> str:
        return (
            f"CredentialWrite(realm={self.realm!r}, username={self.username!r}, "
            f"secret_type={self.secret_type!r}, secret=<redacted "
            f"{self.secret_length} chars>, secret_hash={self.secret_hash!r}, "
            f"status={self.status!r}, tags={self.tags!r}, "
            f"agent={self.agent!r}, task_id={self.task_id!r}, "
            f"artifact_id={self.artifact_id!r}, host={self.host!r}, "
            f"origin={self.origin!r})"
        )


# Identifies a credential: its realm key, username key, secret type and secret hash.
_IdentityKey = tuple[str, str, CredentialType, str]
# Identifies a sighting: its credential, then the keys that `_sighting_keys` returns.
_SightingKey = tuple[uuid.UUID, str, str, str, str, str]

# Keeps a lookup under the number of values that a database accepts in one query.
_LOOKUP_SIZE = 500


def _identity_key(write: CredentialWrite) -> _IdentityKey:
    return (
        _storable_text(write.realm) or "",
        _storable_text(write.username) or "",
        write.secret_type,
        write.secret_hash,
    )


def _sighting_keys(write: CredentialWrite) -> tuple[str, str, str, str, str]:
    return (
        str(write.agent.agent_id) if write.agent is not None else "",
        str(write.task_id) if write.task_id is not None else "",
        str(write.artifact_id) if write.artifact_id is not None else "",
        _storable_text(write.host) or "",
        _storable_text(write.origin) or "",
    )


class CredentialsDatabase(BaseDatabase):
    """SQL persistence port for deduplicated credentials and their sightings.

    A credential is keyed by `(realm_key, username_key, secret_type, secret_hash)`.
    Repeated writes of the same identity merge into one row, recording each distinct
    source as a sighting. Every write runs in one transaction.
    """

    async def upsert(self, write: CredentialWrite) -> tuple[Credential, bool]:
        """Stores one credential, merging it into an existing identity if present.

        Returns the affected credential snapshot and whether it was newly created.
        """
        created_count, _, credentials = await self.upsert_many(writes=[write])
        return credentials[0], created_count == 1

    async def upsert_many(
        self, writes: Sequence[CredentialWrite]
    ) -> tuple[int, int, list[Credential]]:
        """Stores a batch of credentials in one transaction.

        Deduplicates both within the batch and against existing rows. Returns the number
        created, the number merged, and the unique affected credential snapshots in the
        order they were first seen in the batch.
        """
        try:
            return await self._store(writes=writes)
        except DatabaseIntegrityError:
            # On PostgreSQL another writer can insert one of the new credentials first.
            # Nothing was stored, and the second attempt finds that row and merges.
            return await self._store(writes=writes)

    async def _store(
        self, writes: Sequence[CredentialWrite]
    ) -> tuple[int, int, list[Credential]]:
        async with self._session(action="store the credentials", write=True) as session:
            rows = await self._find_rows(session=session, writes=writes)
            sightings = await self._find_sightings(
                session=session, rows=list(rows.values())
            )
            now = utc_now()
            created_count = 0
            affected: dict[uuid.UUID, CredentialDBModel] = {}
            new_sightings: list[CredentialSightingDBModel] = []
            for write in writes:
                identity_key = _identity_key(write=write)
                row = rows.get(identity_key)
                if row is None:
                    row = self._new_row(write=write, now=now)
                    rows[identity_key] = row
                    session.add(row)
                    created_count += 1
                else:
                    self._merge_into(row=row, write=write, now=now)
                affected[row.credential_id] = row

                if not write.has_provenance:
                    continue
                sighting_key = (row.credential_id, *_sighting_keys(write=write))
                sighting = sightings.get(sighting_key)
                if sighting is None:
                    sighting = self._new_sighting(
                        credential_id=row.credential_id, write=write, now=now
                    )
                    sightings[sighting_key] = sighting
                    new_sightings.append(sighting)
                    row.sighting_count += 1
                else:
                    sighting.datetime_last_seen = now
            # The credentials go first, since the sightings refer to them.
            await session.flush()
            session.add_all(new_sightings)
            await session.flush()
            return (
                created_count,
                len(writes) - created_count,
                [row.to_domain_model() for row in affected.values()],
            )

    async def _find_rows(
        self, session: AsyncSession, writes: Sequence[CredentialWrite]
    ) -> dict[_IdentityKey, CredentialDBModel]:
        # Sorted, so that two batches lock the rows they share in the same order.
        identity_keys = sorted({_identity_key(write=write) for write in writes})
        rows: dict[_IdentityKey, CredentialDBModel] = {}
        for chunk in batched(identity_keys, _LOOKUP_SIZE, strict=False):
            found = await session.scalars(
                select(CredentialDBModel)
                .where(
                    tuple_(
                        CredentialDBModel.realm_key,
                        CredentialDBModel.username_key,
                        CredentialDBModel.secret_type,
                        CredentialDBModel.secret_hash,
                    ).in_(chunk)
                )
                .order_by(
                    CredentialDBModel.realm_key,
                    CredentialDBModel.username_key,
                    CredentialDBModel.secret_type,
                    CredentialDBModel.secret_hash,
                )
                .with_for_update()
            )
            for row in found:
                rows[
                    row.realm_key, row.username_key, row.secret_type, row.secret_hash
                ] = row
        return rows

    async def _find_sightings(
        self, session: AsyncSession, rows: Sequence[CredentialDBModel]
    ) -> dict[_SightingKey, CredentialSightingDBModel]:
        sightings: dict[_SightingKey, CredentialSightingDBModel] = {}
        for chunk in batched(rows, _LOOKUP_SIZE, strict=False):
            found = await session.scalars(
                select(CredentialSightingDBModel).where(
                    CredentialSightingDBModel.credential_id.in_(
                        [row.credential_id for row in chunk]
                    )
                )
            )
            for sighting in found:
                sightings[
                    sighting.credential_id,
                    sighting.agent_id_key,
                    sighting.task_id_key,
                    sighting.artifact_id_key,
                    sighting.host_key,
                    sighting.origin,
                ] = sighting
        return sightings

    def _new_row(self, write: CredentialWrite, now: datetime) -> CredentialDBModel:
        realm = _storable_text(write.realm)
        username = _storable_text(write.username)
        return CredentialDBModel(
            credential_id=uuid.uuid4(),
            realm=realm,
            realm_key=realm or "",
            username=username,
            username_key=username or "",
            secret_type=write.secret_type,
            secret_hash=write.secret_hash,
            secret=write.secret,
            secret_length=write.secret_length,
            status=write.status,
            description=_storable_text(write.description) or "",
            tags=list(write.tags),
            credential_data=_storable_data(write.credential_data),
            sighting_count=0,
            datetime_first_seen=now,
            datetime_last_seen=now,
            datetime_updated=now,
        )

    def _new_sighting(
        self, credential_id: uuid.UUID, write: CredentialWrite, now: datetime
    ) -> CredentialSightingDBModel:
        agent_key, task_key, artifact_key, host_key, origin = _sighting_keys(
            write=write
        )
        return CredentialSightingDBModel(
            sighting_id=uuid.uuid4(),
            credential_id=credential_id,
            agent_id=write.agent.agent_id if write.agent is not None else None,
            agent=write.agent.to_json() if write.agent is not None else None,
            task_id=write.task_id,
            artifact_id=write.artifact_id,
            host=_storable_text(write.host),
            origin=origin,
            agent_id_key=agent_key,
            task_id_key=task_key,
            artifact_id_key=artifact_key,
            host_key=host_key,
            datetime_first_seen=now,
            datetime_last_seen=now,
        )

    def _merge_into(
        self, row: CredentialDBModel, write: CredentialWrite, now: datetime
    ) -> None:
        row.datetime_last_seen = max(row.datetime_last_seen, now)
        row.datetime_updated = now
        merged_tags = sorted(set(row.tags) | set(write.tags))
        if merged_tags != list(row.tags):
            row.tags = merged_tags
        # An existing description, status, and existing data keys are authoritative: a
        # re-harvest only fills what is missing and never overwrites what is there.
        if not row.description and write.description:
            row.description = _storable_text(write.description) or ""
        if write.credential_data:
            merged_data = dict(row.credential_data)
            for key, value in _storable_data(write.credential_data).items():
                merged_data.setdefault(key, value)
            row.credential_data = merged_data

    async def find(self, credential_id: uuid.UUID) -> Credential | None:
        async with self._session(action="get the credential by ID") as session:
            row = await session.get(CredentialDBModel, credential_id)
            return row.to_domain_model() if row is not None else None

    async def find_secret(self, credential_id: uuid.UUID) -> CredentialSecret | None:
        async with self._session(action="get the credential secret") as session:
            row = await session.get(
                CredentialDBModel,
                credential_id,
                options=[undefer(CredentialDBModel.secret)],
            )
            return row.to_secret() if row is not None else None

    async def get_sightings(
        self, credential_id: uuid.UUID
    ) -> list[CredentialSighting] | None:
        async with self._session(action="get the credential sightings") as session:
            if await session.get(CredentialDBModel, credential_id) is None:
                return None
            rows = (
                await session.scalars(
                    select(CredentialSightingDBModel)
                    .where(CredentialSightingDBModel.credential_id == credential_id)
                    .order_by(
                        CredentialSightingDBModel.datetime_first_seen,
                        CredentialSightingDBModel.sighting_id,
                    )
                )
            ).all()
            return [row.to_domain_model() for row in rows]

    async def get_all(
        self,
        realm: str | None = None,
        username: str | None = None,
        secret_type: CredentialType | None = None,
        status: CredentialStatus | None = None,
        tag: str | None = None,
        secret_hash: str | None = None,
        agent_id: uuid.UUID | None = None,
        artifact_id: uuid.UUID | None = None,
        ids: Collection[uuid.UUID] | None = None,
        id_prefix: str | None = None,
        search: str | None = None,
        sort: CredentialSort = "datetime_first_seen",
        limit: int | None = None,
        offset: int | None = None,
    ) -> list[Credential]:
        statement = select(CredentialDBModel)
        if realm is not None:
            statement = statement.where(CredentialDBModel.realm == realm)
        if username is not None:
            statement = statement.where(CredentialDBModel.username == username)
        if secret_type is not None:
            statement = statement.where(CredentialDBModel.secret_type == secret_type)
        if status is not None:
            statement = statement.where(CredentialDBModel.status == status)
        if secret_hash is not None:
            statement = statement.where(CredentialDBModel.secret_hash == secret_hash)
        if agent_id is not None:
            statement = statement.where(
                select(CredentialSightingDBModel.sighting_id)
                .where(
                    CredentialSightingDBModel.credential_id
                    == CredentialDBModel.credential_id,
                    CredentialSightingDBModel.agent_id == agent_id,
                )
                .exists()
            )
        if artifact_id is not None:
            statement = statement.where(
                select(CredentialSightingDBModel.sighting_id)
                .where(
                    CredentialSightingDBModel.credential_id
                    == CredentialDBModel.credential_id,
                    CredentialSightingDBModel.artifact_id == artifact_id,
                )
                .exists()
            )
        # JSON array containment is written differently on SQLite and PostgreSQL, so the
        # tag filter runs in Python to behave identically on both. The page is taken
        # after it, so the statement is not paged when a tag is given.
        statement = filter_sort_and_page(
            statement=statement,
            id_column=CredentialDBModel.credential_id,
            search_columns=[
                CredentialDBModel.realm,
                CredentialDBModel.username,
                CredentialDBModel.description,
            ],
            sort_columns={
                "datetime_first_seen": CredentialDBModel.datetime_first_seen,
                "datetime_last_seen": CredentialDBModel.datetime_last_seen,
                # Not `username`, which can be null: the two databases put nulls at
                # opposite ends.
                "username": func.lower(CredentialDBModel.username_key),
            },
            ids=ids,
            id_prefix=id_prefix,
            search=search,
            sort=sort,
            limit=limit if tag is None else None,
            offset=offset if tag is None else None,
        )
        if statement is None:
            return []

        async with self._session(action="get all credentials") as session:
            rows = (await session.scalars(statement)).all()
            if tag is not None:
                matched = [row for row in rows if tag in row.tags]
                rows = matched[offset:][:limit]
            return [row.to_domain_model() for row in rows]

    async def update(
        self,
        credential_id: uuid.UUID,
        status: CredentialStatus | None = None,
        description: str | None = None,
        tags: Sequence[str] | None = None,
        credential_data: dict[str, JsonValue] | None = None,
    ) -> tuple[Credential | None, bool]:
        async with self._session(action="update the credential", write=True) as session:
            row = await session.get(
                CredentialDBModel, credential_id, with_for_update=True
            )
            if row is None:
                return None, False
            changed = False
            if status is not None and row.status != status:
                row.status = status
                changed = True
            if description is not None:
                new_description = _storable_text(description) or ""
                if row.description != new_description:
                    row.description = new_description
                    changed = True
            if tags is not None:
                new_tags = list(tags)
                if list(row.tags) != new_tags:
                    row.tags = new_tags
                    changed = True
            if credential_data is not None:
                new_data = _storable_data(credential_data)
                # Compare by JSON so a type change Python treats as equal (1 vs True,
                # 0 vs False) still counts as a change and is persisted.
                if _json_key(row.credential_data) != _json_key(new_data):
                    row.credential_data = new_data
                    # SQLAlchemy skips a value equal to the old one, as 1 is to True.
                    flag_modified(row, "credential_data")
                    changed = True
            if changed:
                row.datetime_updated = utc_now()
                await session.flush()
            return row.to_domain_model(), changed

    async def delete(self, credential_id: uuid.UUID) -> Credential | None:
        async with self._session(action="delete the credential", write=True) as session:
            row = await session.get(
                CredentialDBModel, credential_id, with_for_update=True
            )
            if row is None:
                return None
            # Snapshot before deleting; `ON DELETE CASCADE` removes the sightings.
            snapshot = row.to_domain_model()
            await session.execute(
                delete(CredentialDBModel).where(
                    CredentialDBModel.credential_id == credential_id
                )
            )
            return snapshot
