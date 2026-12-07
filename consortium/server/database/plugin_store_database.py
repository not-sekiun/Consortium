from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from consortium.server.database.database_models import PluginStoreEntryDBModel
from consortium.server.exceptions.infrastructure_exceptions.database_exceptions import (
    BaseDatabaseError,
)

# Returned by `get` when no entry exists, since `None` is a valid stored JSON value.
MISSING = object()


class PluginStoreDatabase:
    """Persistence layer for the shared plugin store.

    Performs no validation or access control; the `PluginStoreService` is responsible
    for both before delegating here. `session_factory` must provide the
    `async_sessionmaker` interface (called to open a session, and `.begin()` to open a
    transactional one).
    """

    def __init__(self, session_factory: Any) -> None:
        self._session_factory = session_factory

    @asynccontextmanager
    async def _read_only_session(self, action: str) -> AsyncGenerator[AsyncSession]:
        try:
            async with self._session_factory() as session:
                yield session
        except SQLAlchemyError as exc:
            raise BaseDatabaseError(message=f"Failed to {action}.") from exc

    @asynccontextmanager
    async def _transaction_session(self, action: str) -> AsyncGenerator[AsyncSession]:
        try:
            async with self._session_factory.begin() as session:
                yield session
        except SQLAlchemyError as exc:
            raise BaseDatabaseError(message=f"Failed to {action}.") from exc

    async def get(self, namespace: str, collection: str, key: str) -> Any:
        async with self._read_only_session(action="read the plugin store entry") as s:
            entry = await s.get(PluginStoreEntryDBModel, (namespace, collection, key))
            return MISSING if entry is None else entry.value

    async def put(self, namespace: str, collection: str, key: str, value: Any) -> None:
        # Two attempts: if two writers race to insert the same new key, the loser hits
        # a primary key violation and succeeds on the retry by updating instead.
        for attempt in range(2):
            try:
                async with self._transaction_session(
                    action="write the plugin store entry"
                ) as session:
                    entry = await session.get(
                        PluginStoreEntryDBModel, (namespace, collection, key)
                    )
                    now = datetime.now(UTC)
                    if entry is None:
                        session.add(
                            PluginStoreEntryDBModel(
                                namespace=namespace,
                                collection=collection,
                                key=key,
                                value=value,
                                datetime_updated=now,
                            )
                        )
                    else:
                        entry.value = value
                        entry.datetime_updated = now
                return
            except BaseDatabaseError as exc:
                if attempt == 1 or not isinstance(exc.__cause__, IntegrityError):
                    raise

    async def delete(self, namespace: str, collection: str, key: str) -> bool:
        async with self._transaction_session(
            action="delete the plugin store entry"
        ) as session:
            result = await session.execute(
                delete(PluginStoreEntryDBModel).where(
                    PluginStoreEntryDBModel.namespace == namespace,
                    PluginStoreEntryDBModel.collection == collection,
                    PluginStoreEntryDBModel.key == key,
                )
            )
            return result.rowcount > 0

    async def get_all(
        self, namespace: str, collection: str, key_prefix: str | None = None
    ) -> dict[str, Any]:
        statement = select(PluginStoreEntryDBModel).where(
            PluginStoreEntryDBModel.namespace == namespace,
            PluginStoreEntryDBModel.collection == collection,
        )
        if key_prefix:
            statement = statement.where(
                PluginStoreEntryDBModel.key.startswith(key_prefix, autoescape=True)
            )
        statement = statement.order_by(PluginStoreEntryDBModel.key)
        async with self._read_only_session(
            action="read the plugin store collection"
        ) as session:
            rows = (await session.scalars(statement)).all()
            return {row.key: row.value for row in rows}

    async def list_namespaces(self) -> list[str]:
        statement = (
            select(PluginStoreEntryDBModel.namespace)
            .distinct()
            .order_by(PluginStoreEntryDBModel.namespace)
        )
        async with self._read_only_session(
            action="list the plugin store namespaces"
        ) as session:
            return list((await session.scalars(statement)).all())

    async def list_collections(self, namespace: str) -> list[str]:
        statement = (
            select(PluginStoreEntryDBModel.collection)
            .where(PluginStoreEntryDBModel.namespace == namespace)
            .distinct()
            .order_by(PluginStoreEntryDBModel.collection)
        )
        async with self._read_only_session(
            action="list the plugin store collections"
        ) as session:
            return list((await session.scalars(statement)).all())

    async def clear_collection(self, namespace: str, collection: str) -> int:
        async with self._transaction_session(
            action="clear the plugin store collection"
        ) as session:
            result = await session.execute(
                delete(PluginStoreEntryDBModel).where(
                    PluginStoreEntryDBModel.namespace == namespace,
                    PluginStoreEntryDBModel.collection == collection,
                )
            )
            return result.rowcount

    async def delete_namespace(self, namespace: str) -> int:
        async with self._transaction_session(
            action="delete the plugin store namespace"
        ) as session:
            result = await session.execute(
                delete(PluginStoreEntryDBModel).where(
                    PluginStoreEntryDBModel.namespace == namespace
                )
            )
            return result.rowcount
