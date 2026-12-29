from datetime import UTC, datetime
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from consortium.server.database.database_models import ExtensionStoreEntryDBModel
from consortium.server.database.sessions import BaseDatabase

# Returned by `get` when no entry exists, since `None` is a valid stored JSON value.
MISSING = sentinel("MISSING")


class ExtensionStoreDatabase(BaseDatabase):
    """Persistence layer for the shared extension store.

    Performs no validation or access control; the `ExtensionStoreService` is responsible
    for both before delegating here.
    """

    async def get(self, namespace: str, collection: str, key: str) -> Any:
        async with self._session(action="read the extension store entry") as s:
            entry = await s.get(
                ExtensionStoreEntryDBModel, (namespace, collection, key)
            )
            return MISSING if entry is None else entry.value

    async def put(self, namespace: str, collection: str, key: str, value: Any) -> None:
        async with self._session(
            action="write the extension store entry", write=True
        ) as session:
            now = datetime.now(UTC)
            insert_fn = (
                pg_insert
                if session.get_bind().dialect.name == "postgresql"
                else sqlite_insert
            )
            statement = insert_fn(ExtensionStoreEntryDBModel).values(
                namespace=namespace,
                collection=collection,
                key=key,
                value=value,
                datetime_updated=now,
            )
            statement = statement.on_conflict_do_update(
                index_elements=[
                    ExtensionStoreEntryDBModel.namespace,
                    ExtensionStoreEntryDBModel.collection,
                    ExtensionStoreEntryDBModel.key,
                ],
                set_={
                    "value": statement.excluded.value,
                    "datetime_updated": statement.excluded.datetime_updated,
                },
            )
            await session.execute(statement)

    async def delete(self, namespace: str, collection: str, key: str) -> bool:
        async with self._session(
            action="delete the extension store entry", write=True
        ) as session:
            result = await session.execute(
                delete(ExtensionStoreEntryDBModel).where(
                    ExtensionStoreEntryDBModel.namespace == namespace,
                    ExtensionStoreEntryDBModel.collection == collection,
                    ExtensionStoreEntryDBModel.key == key,
                )
            )
            return result.rowcount > 0

    async def get_all(
        self, namespace: str, collection: str, key_prefix: str | None = None
    ) -> dict[str, Any]:
        statement = select(ExtensionStoreEntryDBModel).where(
            ExtensionStoreEntryDBModel.namespace == namespace,
            ExtensionStoreEntryDBModel.collection == collection,
        )
        if key_prefix:
            # Not `startswith()`: SQLite's LIKE ignores case.
            statement = statement.where(
                func.substr(ExtensionStoreEntryDBModel.key, 1, len(key_prefix))
                == key_prefix
            )
        statement = statement.order_by(ExtensionStoreEntryDBModel.key)
        async with self._session(
            action="read the extension store collection"
        ) as session:
            rows = (await session.scalars(statement)).all()
            return {row.key: row.value for row in rows}

    async def get_all_namespaces(self) -> list[str]:
        statement = (
            select(ExtensionStoreEntryDBModel.namespace)
            .distinct()
            .order_by(ExtensionStoreEntryDBModel.namespace)
        )
        async with self._session(
            action="get the extension store namespaces"
        ) as session:
            return list((await session.scalars(statement)).all())

    async def get_all_collections(self, namespace: str) -> list[str]:
        statement = (
            select(ExtensionStoreEntryDBModel.collection)
            .where(ExtensionStoreEntryDBModel.namespace == namespace)
            .distinct()
            .order_by(ExtensionStoreEntryDBModel.collection)
        )
        async with self._session(
            action="get the extension store collections"
        ) as session:
            return list((await session.scalars(statement)).all())

    async def clear_collection(self, namespace: str, collection: str) -> int:
        async with self._session(
            action="clear the extension store collection", write=True
        ) as session:
            result = await session.execute(
                delete(ExtensionStoreEntryDBModel).where(
                    ExtensionStoreEntryDBModel.namespace == namespace,
                    ExtensionStoreEntryDBModel.collection == collection,
                )
            )
            return result.rowcount

    async def delete_namespace(self, namespace: str) -> int:
        async with self._session(
            action="delete the extension store namespace", write=True
        ) as session:
            result = await session.execute(
                delete(ExtensionStoreEntryDBModel).where(
                    ExtensionStoreEntryDBModel.namespace == namespace
                )
            )
            return result.rowcount
