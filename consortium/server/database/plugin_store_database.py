from datetime import UTC, datetime
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.orm.exc import StaleDataError

from consortium.server.database.database_models import PluginStoreEntryDBModel
from consortium.server.database.sessions import BaseDatabase
from consortium.server.exceptions.infrastructure_exceptions.database_exceptions import (
    BaseDatabaseError,
    DatabaseIntegrityError,
)

# Returned by `get` when no entry exists, since `None` is a valid stored JSON value.
MISSING = object()


class PluginStoreDatabase(BaseDatabase):
    """Persistence layer for the shared plugin store.

    Performs no validation or access control; the `PluginStoreService` is responsible
    for both before delegating here.
    """

    async def get(self, namespace: str, collection: str, key: str) -> Any:
        async with self._session(action="read the plugin store entry") as s:
            entry = await s.get(PluginStoreEntryDBModel, (namespace, collection, key))
            return MISSING if entry is None else entry.value

    async def put(self, namespace: str, collection: str, key: str, value: Any) -> None:
        # Two attempts, since a write can race another writer. If both insert the same
        # new key, the loser hits a primary key violation and its retry updates instead;
        # if the entry is deleted between this read and its update, the update matches
        # no row and the retry inserts instead.
        for attempt in range(2):
            try:
                async with self._session(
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
            except DatabaseIntegrityError:
                if attempt == 1:
                    raise
            except StaleDataError as exc:
                if attempt == 1:
                    raise BaseDatabaseError(
                        message="Failed to write the plugin store entry."
                    ) from exc

    async def delete(self, namespace: str, collection: str, key: str) -> bool:
        async with self._session(action="delete the plugin store entry") as session:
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
        async with self._session(action="read the plugin store collection") as session:
            rows = (await session.scalars(statement)).all()
            return {row.key: row.value for row in rows}

    async def list_namespaces(self) -> list[str]:
        statement = (
            select(PluginStoreEntryDBModel.namespace)
            .distinct()
            .order_by(PluginStoreEntryDBModel.namespace)
        )
        async with self._session(action="list the plugin store namespaces") as session:
            return list((await session.scalars(statement)).all())

    async def list_collections(self, namespace: str) -> list[str]:
        statement = (
            select(PluginStoreEntryDBModel.collection)
            .where(PluginStoreEntryDBModel.namespace == namespace)
            .distinct()
            .order_by(PluginStoreEntryDBModel.collection)
        )
        async with self._session(action="list the plugin store collections") as session:
            return list((await session.scalars(statement)).all())

    async def clear_collection(self, namespace: str, collection: str) -> int:
        async with self._session(action="clear the plugin store collection") as session:
            result = await session.execute(
                delete(PluginStoreEntryDBModel).where(
                    PluginStoreEntryDBModel.namespace == namespace,
                    PluginStoreEntryDBModel.collection == collection,
                )
            )
            return result.rowcount

    async def delete_namespace(self, namespace: str) -> int:
        async with self._session(action="delete the plugin store namespace") as session:
            result = await session.execute(
                delete(PluginStoreEntryDBModel).where(
                    PluginStoreEntryDBModel.namespace == namespace
                )
            )
            return result.rowcount
