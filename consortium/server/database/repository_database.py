import copy
import json
import uuid
from collections.abc import Iterable
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, cast

from pydantic import JsonValue
from sqlalchemy import CursorResult, delete, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.exc import StaleDataError

from consortium.server.database.database_models import RepositoryResourceDBModel
from consortium.server.database.sessions import read_only_session, transaction_session
from consortium.server.models.repository_models import RepositoryName


@dataclass(frozen=True)
class RepositoryResourceRecord:
    """Durable metadata record for a repository resource stored in SQL.

    Resource bytes live on disk; this record carries only the metadata that survives
    restart and hydrates a live `RepositoryFile` or `RepositoryDirectory`.
    """

    resource_id: uuid.UUID
    name: str
    description: str
    datetime_created: datetime
    is_directory: bool
    data: dict[str, JsonValue]


def _to_record(row: RepositoryResourceDBModel) -> RepositoryResourceRecord:
    return RepositoryResourceRecord(
        resource_id=row.resource_id,
        name=row.name,
        description=row.description,
        datetime_created=row.datetime_created,
        is_directory=row.is_directory,
        data=copy.deepcopy(row.data),
    )


def _ensure_json_serializable(data: dict[str, JsonValue]) -> dict[str, JsonValue]:
    # Fail with TypeError before opening a transaction so non-serializable caller data
    # propagates as a caller defect rather than being wrapped as a database error.
    json.dumps(data)
    return copy.deepcopy(data)


class RepositoryDatabase:
    """SQL persistence port for repository resource metadata.

    Stores metadata for every repository (assets, artifacts, payloads, ...) in the
    shared `repository_resources` table partitioned by `repository`.
    """

    def __init__(self, session_factory: Any) -> None:
        self._session_factory = session_factory

    def _read_only_session(
        self, action: str
    ) -> AbstractAsyncContextManager[AsyncSession]:
        return read_only_session(session_factory=self._session_factory, action=action)

    def _transaction_session(
        self, action: str
    ) -> AbstractAsyncContextManager[AsyncSession]:
        return transaction_session(session_factory=self._session_factory, action=action)

    async def get_all_resources(
        self, repository: RepositoryName
    ) -> list[RepositoryResourceRecord]:
        statement = (
            select(RepositoryResourceDBModel)
            .where(RepositoryResourceDBModel.repository == repository)
            .order_by(
                RepositoryResourceDBModel.datetime_created,
                RepositoryResourceDBModel.resource_id,
            )
        )
        async with self._read_only_session(
            action="get all repository resources"
        ) as session:
            result = await session.scalars(statement)
            return [_to_record(row) for row in result.all()]

    async def get_resource_by_resource_id(
        self, repository: RepositoryName, resource_id: uuid.UUID
    ) -> RepositoryResourceRecord | None:
        async with self._read_only_session(
            action="get the repository resource by ID"
        ) as session:
            row = await session.get(
                RepositoryResourceDBModel, (repository, resource_id)
            )
            return _to_record(row) if row is not None else None

    async def create_resource(
        self, repository: RepositoryName, record: RepositoryResourceRecord
    ) -> RepositoryResourceRecord:
        serialized_data = _ensure_json_serializable(record.data)
        async with self._transaction_session(
            action="create the repository resource"
        ) as session:
            datetime_created = (
                record.datetime_created.astimezone(UTC)
                if record.datetime_created.tzinfo is not None
                else record.datetime_created
            )
            row = RepositoryResourceDBModel(
                repository=repository,
                resource_id=record.resource_id,
                name=record.name,
                description=record.description,
                datetime_created=datetime_created,
                is_directory=record.is_directory,
                data=serialized_data,
            )
            session.add(row)
            await session.flush()
            return _to_record(row)

    async def update_resource_by_resource_id(
        self,
        repository: RepositoryName,
        resource_id: uuid.UUID,
        *,
        name: str | None = None,
        description: str | None = None,
        data: dict[str, JsonValue] | None = None,
    ) -> RepositoryResourceRecord | None:
        serialized_data = _ensure_json_serializable(data) if data is not None else None
        try:
            async with self._transaction_session(
                action="update the repository resource"
            ) as session:
                row = await session.get(
                    RepositoryResourceDBModel, (repository, resource_id)
                )
                if row is None:
                    return None
                if name is not None:
                    row.name = name
                if description is not None:
                    row.description = description
                if serialized_data is not None:
                    row.data = serialized_data
                await session.flush()
                return _to_record(row)
        except StaleDataError:
            return None

    async def delete_resource_by_resource_id(
        self, repository: RepositoryName, resource_id: uuid.UUID
    ) -> bool:
        async with self._transaction_session(
            action="delete the repository resource"
        ) as session:
            result = cast(
                CursorResult[Any],
                await session.execute(
                    delete(RepositoryResourceDBModel).where(
                        RepositoryResourceDBModel.repository == repository,
                        RepositoryResourceDBModel.resource_id == resource_id,
                    )
                ),
            )
            return bool(result.rowcount)

    async def delete_resources_by_resource_ids(
        self, repository: RepositoryName, resource_ids: Iterable[uuid.UUID]
    ) -> int:
        ids = list(resource_ids)
        if not ids:
            return 0
        async with self._transaction_session(
            action="delete reconciled repository resources"
        ) as session:
            result = cast(
                CursorResult[Any],
                await session.execute(
                    delete(RepositoryResourceDBModel).where(
                        RepositoryResourceDBModel.repository == repository,
                        RepositoryResourceDBModel.resource_id.in_(ids),
                    )
                ),
            )
            return int(result.rowcount or 0)
