from datetime import UTC, datetime
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.orm.attributes import flag_modified
from sqlalchemy.orm.exc import StaleDataError

from consortium.server.database.database_models import ExtensionStoreEntryDBModel
from consortium.server.database.sessions import BaseDatabase
from consortium.server.exceptions.infrastructure_exceptions.database_exceptions import (
    BaseDatabaseError,
    DatabaseIntegrityError,
)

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
        # Two attempts, since a write can race another writer. If both insert the same
        # new key, the loser hits a primary key violation and its retry updates instead;
        # if the entry is deleted between this read and its update, the update matches
        # no row and the retry inserts instead.
        for attempt in range(2):
            try:
                async with self._session(
                    action="write the extension store entry"
                ) as session:
                    entry = await session.get(
                        ExtensionStoreEntryDBModel, (namespace, collection, key)
                    )
                    now = datetime.now(UTC)
                    if entry is None:
                        session.add(
                            ExtensionStoreEntryDBModel(
                                namespace=namespace,
                                collection=collection,
                                key=key,
                                value=value,
                                datetime_updated=now,
                            )
                        )
                    else:
                        entry.value = value
                        # SQLAlchemy skips a value equal to the old one, as 1 is to True.
                        flag_modified(entry, "value")
                        entry.datetime_updated = now
                return
            except DatabaseIntegrityError:
                if attempt == 1:
                    raise
            except StaleDataError as exc:
                if attempt == 1:
                    raise BaseDatabaseError(
                        message="Failed to write the extension store entry."
                    ) from exc

    async def delete(self, namespace: str, collection: str, key: str) -> bool:
        async with self._session(action="delete the extension store entry") as session:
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
            action="clear the extension store collection"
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
            action="delete the extension store namespace"
        ) as session:
            result = await session.execute(
                delete(ExtensionStoreEntryDBModel).where(
                    ExtensionStoreEntryDBModel.namespace == namespace
                )
            )
            return result.rowcount
