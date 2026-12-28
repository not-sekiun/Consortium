import json
import re
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, cast

from pydantic import JsonValue
from sqlalchemy import CursorResult, delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from consortium.api.models.enums import CredentialStatus, CredentialType
from consortium.framework._core.utils import utc_now
from consortium.framework.objects.credential_objects import (
    Credential,
    CredentialAgentReference,
    CredentialSecret,
    CredentialSighting,
)
from consortium.server.database.database_models import (
    CredentialDBModel,
    CredentialSightingDBModel,
)
from consortium.server.database.sessions import BaseDatabase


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


def _identity(write: CredentialWrite) -> tuple[str | None, str | None, str, str]:
    realm = _storable_text(write.realm)
    username = _storable_text(write.username)
    return realm, username, realm or "", username or ""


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
        now = utc_now()
        async with self._session(action="store the credential") as session:
            row, created = await self._upsert_in_session(
                session=session, write=write, now=now
            )
            await session.flush()
            return row.to_domain_model(), created

    async def upsert_many(
        self, writes: Sequence[CredentialWrite]
    ) -> tuple[int, int, list[Credential]]:
        """Stores a batch of credentials in one transaction.

        Deduplicates both within the batch and against existing rows. Returns the number
        created, the number merged, and the unique affected credential snapshots in the
        order they were first seen in the batch.
        """
        now = utc_now()
        created_count = 0
        merged_count = 0
        ordered_ids: list[uuid.UUID] = []
        affected: dict[uuid.UUID, CredentialDBModel] = {}
        async with self._session(action="store the credentials") as session:
            for write in writes:
                row, created = await self._upsert_in_session(
                    session=session, write=write, now=now
                )
                if created:
                    created_count += 1
                else:
                    merged_count += 1
                if row.credential_id not in affected:
                    ordered_ids.append(row.credential_id)
                affected[row.credential_id] = row
            await session.flush()
            credentials = [
                affected[credential_id].to_domain_model()
                for credential_id in ordered_ids
            ]
        return created_count, merged_count, credentials

    async def _upsert_in_session(
        self, session: AsyncSession, write: CredentialWrite, now: datetime
    ) -> tuple[CredentialDBModel, bool]:
        row = await self._find_identity_row(session=session, write=write)
        if row is None:
            try:
                # A SAVEPOINT isolates the insert so a concurrent insert of the same
                # identity (possible on PostgreSQL READ COMMITTED; SQLite serializes
                # writers and never hits it) rolls back to here, leaving the outer
                # transaction usable, and we re-read and merge instead.
                async with session.begin_nested():
                    row = self._new_row(write=write, now=now)
                    session.add(row)
                    if write.has_provenance:
                        row.sighting_count = 1
                        session.add(
                            self._new_sighting(
                                credential_id=row.credential_id, write=write, now=now
                            )
                        )
                    await session.flush()
                return row, True
            except IntegrityError:
                row = await self._find_identity_row(session=session, write=write)
                if row is None:
                    # The conflict was not our identity constraint, or the winning row
                    # was deleted again before the re-read. Re-raise so the session
                    # layer converts it into a database error rather than crashing.
                    raise
        await self._merge_into(session=session, row=row, write=write, now=now)
        return row, False

    async def _find_identity_row(
        self, session: AsyncSession, write: CredentialWrite
    ) -> CredentialDBModel | None:
        _, _, realm_key, username_key = _identity(write=write)
        return (
            await session.scalars(
                select(CredentialDBModel)
                .where(
                    CredentialDBModel.realm_key == realm_key,
                    CredentialDBModel.username_key == username_key,
                    CredentialDBModel.secret_type == write.secret_type,
                    CredentialDBModel.secret_hash == write.secret_hash,
                )
                # Serialize concurrent merges into the same credential on PostgreSQL so
                # a sighting insert, sighting_count bump, and tag/data merge cannot race
                # (SQLite ignores row locks and serializes writers anyway).
                .with_for_update()
            )
        ).one_or_none()

    def _new_row(self, write: CredentialWrite, now: datetime) -> CredentialDBModel:
        realm, username, realm_key, username_key = _identity(write=write)
        return CredentialDBModel(
            credential_id=uuid.uuid4(),
            realm=realm,
            realm_key=realm_key,
            username=username,
            username_key=username_key,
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

    async def _merge_into(
        self,
        session: AsyncSession,
        row: CredentialDBModel,
        write: CredentialWrite,
        now: datetime,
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
        if write.has_provenance:
            await self._record_sighting(session=session, row=row, write=write, now=now)

    async def _record_sighting(
        self,
        session: AsyncSession,
        row: CredentialDBModel,
        write: CredentialWrite,
        now: datetime,
    ) -> None:
        agent_key, task_key, artifact_key, host_key, origin = _sighting_keys(
            write=write
        )
        existing = (
            await session.scalars(
                select(CredentialSightingDBModel).where(
                    CredentialSightingDBModel.credential_id == row.credential_id,
                    CredentialSightingDBModel.agent_id_key == agent_key,
                    CredentialSightingDBModel.task_id_key == task_key,
                    CredentialSightingDBModel.artifact_id_key == artifact_key,
                    CredentialSightingDBModel.host_key == host_key,
                    CredentialSightingDBModel.origin == origin,
                )
            )
        ).one_or_none()
        if existing is not None:
            existing.datetime_last_seen = now
            return
        session.add(
            self._new_sighting(credential_id=row.credential_id, write=write, now=now)
        )
        row.sighting_count = row.sighting_count + 1

    async def find(self, credential_id: uuid.UUID) -> Credential | None:
        async with self._session(action="get the credential by ID") as session:
            row = await session.get(CredentialDBModel, credential_id)
            return row.to_domain_model() if row is not None else None

    async def find_secret(self, credential_id: uuid.UUID) -> CredentialSecret | None:
        async with self._session(action="get the credential secret") as session:
            row = await session.get(CredentialDBModel, credential_id)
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
        limit: int | None = None,
        offset: int = 0,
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
        statement = statement.order_by(
            CredentialDBModel.datetime_first_seen,
            CredentialDBModel.credential_id,
        )

        async with self._session(action="get all credentials") as session:
            if tag is None:
                if offset:
                    statement = statement.offset(offset)
                if limit is not None:
                    statement = statement.limit(limit)
                rows = (await session.scalars(statement)).all()
                return [row.to_domain_model() for row in rows]
            # JSON array containment is written differently on SQLite and PostgreSQL, so
            # the tag filter and its slice run in Python to behave identically on both.
            rows = (await session.scalars(statement)).all()
            matched = [row for row in rows if tag in row.tags]
            sliced = (
                matched[offset:] if limit is None else matched[offset : offset + limit]
            )
            return [row.to_domain_model() for row in sliced]

    async def update(
        self,
        credential_id: uuid.UUID,
        status: CredentialStatus | None = None,
        description: str | None = None,
        tags: Sequence[str] | None = None,
        credential_data: dict[str, JsonValue] | None = None,
    ) -> tuple[Credential | None, bool]:
        async with self._session(action="update the credential") as session:
            row = await session.get(CredentialDBModel, credential_id)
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
                    changed = True
            if changed:
                row.datetime_updated = utc_now()
                await session.flush()
            return row.to_domain_model(), changed

    async def delete(self, credential_id: uuid.UUID) -> Credential | None:
        async with self._session(action="delete the credential") as session:
            row = await session.get(CredentialDBModel, credential_id)
            if row is None:
                return None
            # Snapshot before deleting; `ON DELETE CASCADE` removes the sightings.
            snapshot = row.to_domain_model()
            # A conditional DELETE reports how many rows it removed, so a credential
            # deleted concurrently between the read and here returns not-found (0 rows)
            # instead of reporting a second successful delete.
            result = cast(
                "CursorResult[Any]",
                await session.execute(
                    delete(CredentialDBModel).where(
                        CredentialDBModel.credential_id == credential_id
                    )
                ),
            )
            if result.rowcount == 0:
                return None
            return snapshot
