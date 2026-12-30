import json
import uuid
from collections.abc import Collection, Iterable
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified
from sqlalchemy.orm.exc import StaleDataError

from consortium.api.models.encryption_models import (
    EncryptionKeySort,
    EncryptionProfileSort,
)
from consortium.api.models.enums import EncryptionKeyAlgorithm, EncryptionKeyKind
from consortium.framework.crypto import PipelineSpecModel
from consortium.framework.objects.encryption_objects import (
    EncryptionKey,
    EncryptionKeySecret,
    EncryptionProfile,
)
from consortium.server.database.collection_queries import filter_sort_and_page
from consortium.server.database.database_models import (
    EncryptionKeyDBModel,
    EncryptionProfileDBModel,
    EncryptionProfileKeyDBModel,
)
from consortium.server.database.sessions import BaseDatabase
from consortium.server.exceptions.infrastructure_exceptions.database_exceptions import (
    DatabaseReferenceNotFoundError,
)
from consortium.server.utils.uuid_utils import parse_uuid


async def _require_keys(session: AsyncSession, key_ids: Iterable[uuid.UUID]) -> None:
    # Write sessions acquire SQLite's write lock up front via BEGIN IMMEDIATE, while
    # FOR KEY SHARE locks each key row on PostgreSQL. A concurrent delete of the key
    # therefore waits for this transaction, then fails on the foreign key.
    for key_id in key_ids:
        key = await session.get(
            EncryptionKeyDBModel,
            key_id,
            with_for_update={"read": True, "key_share": True},
        )
        if key is None:
            raise DatabaseReferenceNotFoundError(
                message=f"No encryption key has the ID '{key_id}'.",
                detail={"key_id": str(key_id)},
            )


def _json_key(value: object) -> str:
    # Python considers 1 and `True` equal, but they are different JSON.
    return json.dumps(value, sort_keys=True)


class EncryptionDatabase(BaseDatabase):
    """Persistence for managed encryption keys and profiles.

    Performs no validation or algorithm checks; the `EncryptionService` does both before
    delegating here. Every method converts SQLAlchemy failures into `BaseDatabaseError`
    subclasses through `BaseDatabase._session`.
    """

    async def create_key(
        self,
        name: str,
        description: str,
        kind: EncryptionKeyKind,
        algorithm: EncryptionKeyAlgorithm,
        secret_material: bytes,
        public_material: bytes | None,
        issuer_key_id: uuid.UUID | None,
        certificate_info: dict[str, Any] | None,
        key_data: dict[str, Any],
    ) -> EncryptionKey:
        now = datetime.now(UTC)
        async with self._session(
            action="create the encryption key", write=True
        ) as session:
            if issuer_key_id is not None:
                await _require_keys(session=session, key_ids=(issuer_key_id,))
            key = EncryptionKeyDBModel(
                key_id=uuid.uuid4(),
                name=name,
                description=description,
                kind=kind,
                algorithm=algorithm,
                secret_material=secret_material,
                public_material=public_material,
                issuer_key_id=issuer_key_id,
                certificate_info=certificate_info,
                key_data=key_data,
                datetime_created=now,
                datetime_updated=now,
            )
            session.add(key)
            await session.flush()
            return key.to_domain_model()

    async def find_key(self, key_id: str | uuid.UUID) -> EncryptionKey | None:
        parsed = parse_uuid(value=key_id)
        if parsed is None:
            return None
        async with self._session(action="get the encryption key by ID") as session:
            key = await session.get(EncryptionKeyDBModel, parsed)
            return key.to_domain_model() if key is not None else None

    async def find_key_by_name(self, name: str) -> EncryptionKey | None:
        async with self._session(action="get the encryption key by name") as session:
            key = (
                await session.scalars(
                    select(EncryptionKeyDBModel).where(
                        EncryptionKeyDBModel.name == name
                    )
                )
            ).one_or_none()
            return key.to_domain_model() if key is not None else None

    async def get_all_keys(
        self,
        kind: EncryptionKeyKind | None = None,
        algorithm: EncryptionKeyAlgorithm | None = None,
        ids: Collection[uuid.UUID] | None = None,
        id_prefix: str | None = None,
        search: str | None = None,
        sort: EncryptionKeySort = "datetime_created",
        limit: int | None = None,
        offset: int | None = None,
    ) -> list[EncryptionKey]:
        statement = select(EncryptionKeyDBModel)
        if kind is not None:
            statement = statement.where(EncryptionKeyDBModel.kind == kind)
        if algorithm is not None:
            statement = statement.where(EncryptionKeyDBModel.algorithm == algorithm)
        statement = filter_sort_and_page(
            statement=statement,
            id_column=EncryptionKeyDBModel.key_id,
            search_columns=[
                EncryptionKeyDBModel.name,
                EncryptionKeyDBModel.description,
            ],
            sort_columns={
                "datetime_created": EncryptionKeyDBModel.datetime_created,
                "name": func.lower(EncryptionKeyDBModel.name),
            },
            ids=ids,
            id_prefix=id_prefix,
            search=search,
            sort=sort,
            limit=limit,
            offset=offset,
        )
        if statement is None:
            return []

        async with self._session(action="get all encryption keys") as session:
            rows = (await session.scalars(statement)).all()
            return [row.to_domain_model() for row in rows]

    async def find_key_secret(
        self, key_id: str | uuid.UUID
    ) -> EncryptionKeySecret | None:
        parsed = parse_uuid(value=key_id)
        if parsed is None:
            return None
        async with self._session(action="get the encryption key secret") as session:
            key = await session.get(EncryptionKeyDBModel, parsed)
            return key.to_secret() if key is not None else None

    async def update_key(
        self,
        key_id: str | uuid.UUID,
        name: str | None = None,
        description: str | None = None,
        key_data: dict[str, Any] | None = None,
    ) -> tuple[EncryptionKey | None, bool]:
        """Returns the key, or `None` if there is none, and whether it changed."""
        parsed = parse_uuid(value=key_id)
        if parsed is None:
            return None, False
        try:
            async with self._session(
                action="update the encryption key", write=True
            ) as session:
                key = await session.get(
                    EncryptionKeyDBModel, parsed, with_for_update=True
                )
                if key is None:
                    return None, False
                changed = False
                if name is not None and name != key.name:
                    key.name = name
                    changed = True
                if description is not None and description != key.description:
                    key.description = description
                    changed = True
                if key_data is not None and _json_key(value=key_data) != _json_key(
                    value=key.key_data
                ):
                    key.key_data = key_data
                    # SQLAlchemy skips a value equal to the old one, as 1 is to True.
                    flag_modified(key, "key_data")
                    changed = True
                if changed:
                    key.datetime_updated = datetime.now(UTC)
                    await session.flush()
                return key.to_domain_model(), changed
        except StaleDataError:
            return None, False

    async def delete_key(
        self, key_id: str | uuid.UUID
    ) -> tuple[EncryptionKey | None, bool]:
        """Returns the key, or `None` if there is none, and whether it was deleted.

        A key that a profile references is not deleted.
        """
        parsed = parse_uuid(value=key_id)
        if parsed is None:
            return None, False
        async with self._session(
            action="delete the encryption key", write=True
        ) as session:
            # The lock makes a profile that is about to reference the key wait, so the
            # count stays right until the delete.
            row = await session.get(EncryptionKeyDBModel, parsed, with_for_update=True)
            if row is None:
                return None, False
            key = row.to_domain_model()
            references = await session.scalar(
                select(func.count())
                .select_from(EncryptionProfileKeyDBModel)
                .where(EncryptionProfileKeyDBModel.key_id == parsed)
            )
            if references:
                return key, False
            await session.execute(
                delete(EncryptionKeyDBModel).where(
                    EncryptionKeyDBModel.key_id == parsed
                )
            )
            return key, True

    async def create_profile(
        self,
        name: str,
        description: str,
        spec: PipelineSpecModel,
        profile_data: dict[str, Any],
    ) -> EncryptionProfile:
        now = datetime.now(UTC)
        key_ids = {uuid.UUID(ref) for ref in spec.referenced_key_refs()}
        async with self._session(
            action="create the encryption profile", write=True
        ) as session:
            await _require_keys(session=session, key_ids=key_ids)
            profile = EncryptionProfileDBModel(
                profile_id=uuid.uuid4(),
                name=name,
                description=description,
                spec=spec.model_dump(mode="json"),
                profile_data=profile_data,
                datetime_created=now,
                datetime_updated=now,
            )
            session.add(profile)
            await session.flush()
            session.add_all(
                EncryptionProfileKeyDBModel(
                    profile_id=profile.profile_id, key_id=key_id
                )
                for key_id in key_ids
            )
            await session.flush()
            return profile.to_domain_model()

    async def find_profile(
        self, profile_id: str | uuid.UUID
    ) -> EncryptionProfile | None:
        parsed = parse_uuid(value=profile_id)
        if parsed is None:
            return None
        async with self._session(action="get the encryption profile by ID") as session:
            profile = await session.get(EncryptionProfileDBModel, parsed)
            return profile.to_domain_model() if profile is not None else None

    async def find_profile_by_name(self, name: str) -> EncryptionProfile | None:
        async with self._session(
            action="get the encryption profile by name"
        ) as session:
            profile = (
                await session.scalars(
                    select(EncryptionProfileDBModel).where(
                        EncryptionProfileDBModel.name == name
                    )
                )
            ).one_or_none()
            return profile.to_domain_model() if profile is not None else None

    async def get_all_profiles(
        self,
        ids: Collection[uuid.UUID] | None = None,
        id_prefix: str | None = None,
        search: str | None = None,
        sort: EncryptionProfileSort = "datetime_created",
        limit: int | None = None,
        offset: int | None = None,
    ) -> list[EncryptionProfile]:
        statement = select(EncryptionProfileDBModel)
        statement = filter_sort_and_page(
            statement=statement,
            id_column=EncryptionProfileDBModel.profile_id,
            search_columns=[
                EncryptionProfileDBModel.name,
                EncryptionProfileDBModel.description,
            ],
            sort_columns={
                "datetime_created": EncryptionProfileDBModel.datetime_created,
                "name": func.lower(EncryptionProfileDBModel.name),
            },
            ids=ids,
            id_prefix=id_prefix,
            search=search,
            sort=sort,
            limit=limit,
            offset=offset,
        )
        if statement is None:
            return []

        async with self._session(action="get all encryption profiles") as session:
            rows = (await session.scalars(statement)).all()
            return [row.to_domain_model() for row in rows]

    async def update_profile(
        self,
        profile_id: str | uuid.UUID,
        name: str | None = None,
        description: str | None = None,
        spec: PipelineSpecModel | None = None,
        profile_data: dict[str, Any] | None = None,
    ) -> tuple[EncryptionProfile | None, bool]:
        """Returns the profile, or `None` if there is none, and whether it changed."""
        parsed = parse_uuid(value=profile_id)
        if parsed is None:
            return None, False
        try:
            async with self._session(
                action="update the encryption profile", write=True
            ) as session:
                profile = await session.get(
                    EncryptionProfileDBModel, parsed, with_for_update=True
                )
                if profile is None:
                    return None, False
                changed = False
                if name is not None and name != profile.name:
                    profile.name = name
                    changed = True
                if description is not None and description != profile.description:
                    profile.description = description
                    changed = True
                if profile_data is not None and _json_key(
                    value=profile_data
                ) != _json_key(value=profile.profile_data):
                    profile.profile_data = profile_data
                    # SQLAlchemy skips a value equal to the old one, as 1 is to True.
                    flag_modified(profile, "profile_data")
                    changed = True
                if spec is not None and spec.model_dump(mode="json") != profile.spec:
                    key_ids = {uuid.UUID(ref) for ref in spec.referenced_key_refs()}
                    await _require_keys(session=session, key_ids=key_ids)
                    profile.spec = spec.model_dump(mode="json")
                    changed = True
                    await session.execute(
                        delete(EncryptionProfileKeyDBModel).where(
                            EncryptionProfileKeyDBModel.profile_id == parsed
                        )
                    )
                    await session.flush()
                    session.add_all(
                        EncryptionProfileKeyDBModel(profile_id=parsed, key_id=key_id)
                        for key_id in key_ids
                    )
                if changed:
                    profile.datetime_updated = datetime.now(UTC)
                    await session.flush()
                return profile.to_domain_model(), changed
        except StaleDataError:
            return None, False

    async def delete_profile(
        self, profile_id: str | uuid.UUID
    ) -> EncryptionProfile | None:
        parsed = parse_uuid(value=profile_id)
        if parsed is None:
            return None
        async with self._session(
            action="delete the encryption profile", write=True
        ) as session:
            row = await session.get(
                EncryptionProfileDBModel, parsed, with_for_update=True
            )
            if row is None:
                return None
            profile = row.to_domain_model()
            await session.execute(
                delete(EncryptionProfileDBModel).where(
                    EncryptionProfileDBModel.profile_id == parsed
                )
            )
            return profile

    async def find_profile_with_key_secrets(
        self, profile_id: str | uuid.UUID
    ) -> tuple[EncryptionProfile, dict[str, EncryptionKeySecret]] | None:
        """Loads a profile and the secrets of every key its spec references, atomically.

        The dictionary is keyed by canonical key ID string.
        """
        parsed = parse_uuid(value=profile_id)
        if parsed is None:
            return None
        async with self._session(
            action="get the encryption profile and its keys"
        ) as session:
            # One statement, because two would not see the same state of the database: the
            # profile's key could be replaced and deleted in between.
            rows = (
                await session.execute(
                    select(EncryptionProfileDBModel, EncryptionKeyDBModel)
                    .outerjoin(
                        EncryptionProfileKeyDBModel,
                        EncryptionProfileKeyDBModel.profile_id
                        == EncryptionProfileDBModel.profile_id,
                    )
                    .outerjoin(
                        EncryptionKeyDBModel,
                        EncryptionKeyDBModel.key_id
                        == EncryptionProfileKeyDBModel.key_id,
                    )
                    .where(EncryptionProfileDBModel.profile_id == parsed)
                )
            ).all()
            if not rows:
                return None
            # A profile without keys is one row with no key in it.
            secrets = {
                str(key.key_id): key.to_secret() for _, key in rows if key is not None
            }
            return rows[0][0].to_domain_model(), secrets
