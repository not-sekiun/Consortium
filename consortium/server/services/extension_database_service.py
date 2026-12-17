from typing import TYPE_CHECKING, Any

from sqlalchemy.ext.asyncio import AsyncEngine

if TYPE_CHECKING:
    from consortium.server.services.database_service import DatabaseService
    from consortium.server.services.extension_store_service import ExtensionStoreService


class ExtensionDatabaseService:
    """An extension's view of the server's persistent extension store.

    Available to every extension as `self.services.database`. Data is JSON and is
    organised into named collections of key/value entries, similar to an IndexedDB
    object store. Everything is scoped to a namespace the server fixes to the
    extension's label (see `ExtensionStoreService.for_extension`), so an extension can
    neither read nor modify another extension's data. The objects an extension creates
    (listeners, agent generators and their build steps, agent capabilities) share its
    namespace. Data persists across server restarts and extension unloads.

    Raises (from any method):
        ExtensionStoreInvalidIdentifierError: If a collection name or key is empty or
            longer than 255 characters.
        ExtensionStoreValueNotSerializableError: If a written value is not valid JSON.
        DatabaseNotStartedError: If the database has not been started.
        DatabaseOperationError: If the database operation fails.
    """

    def __init__(
        self,
        namespace: str,
        store: ExtensionStoreService,
        database_service: DatabaseService,
    ) -> None:
        self._namespace = namespace
        self._store = store
        self._database_service = database_service

    def __str__(self) -> str:
        return f"Extension Database Service ({self._namespace})"

    def __repr__(self) -> str:
        return f"ExtensionDatabaseService(namespace={self._namespace!r})"

    @property
    def namespace(self) -> str:
        """The namespace that all of this extension's data is stored under."""
        return self._namespace

    async def get(self, collection: str, key: str, default: Any = None) -> Any:
        """Returns the value stored under `key` in `collection`, or `default` if the
        entry does not exist.
        """
        return await self._store.get(self._namespace, collection, key, default)

    async def put(self, collection: str, key: str, value: Any) -> None:
        """Stores a JSON serializable `value`, replacing any existing entry."""
        await self._store.put(self._namespace, collection, key, value)

    async def delete(self, collection: str, key: str) -> bool:
        """Deletes an entry. Returns whether the entry existed."""
        return await self._store.delete(self._namespace, collection, key)

    async def get_all(
        self, collection: str, key_prefix: str | None = None
    ) -> dict[str, Any]:
        """Returns all entries of a collection ordered by key, optionally limited to
        keys starting with `key_prefix`.
        """
        return await self._store.get_all(self._namespace, collection, key_prefix)

    async def list_collections(self) -> list[str]:
        """Returns the names of this extension's non-empty collections."""
        return await self._store.list_collections(self._namespace)

    async def clear_collection(self, collection: str) -> int:
        """Deletes every entry of a collection. Returns the number deleted."""
        return await self._store.clear_collection(self._namespace, collection)

    @property
    def engine(self) -> AsyncEngine:
        """The raw SQLAlchemy engine, for advanced use only.

        This bypasses the extension store's namespacing and isolation entirely. Prefer
        the store methods above. If you create your own tables, prefix their names with
        your extension's label, never touch tables you did not create, and manage their
        migrations and cleanup yourself.

        Raises:
            DatabaseNotStartedError: If the database has not been started.
        """
        return self._database_service.engine
