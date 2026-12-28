from abc import abstractmethod
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncEngine


class ExtensionDatabaseServiceProtocol(Protocol):
    """An extension's view of the server's extension store.

    Available to every extension as `self.services.extension_database_service`. Data
    is JSON and is organised into named collections of key/value entries. Collection
    methods are scoped to the extension's label. All objects created from the same
    extension share that namespace. Entries survive extension unloads and, with a
    persistent database, server restarts.

    Raises (from any method):
        ExtensionStoreInvalidIdentifierError: If a collection name or key is empty, is
            not a string, or is longer than 255 characters.
        ExtensionStoreValueNotSerializableError: If a written value is not valid JSON.
        DatabaseNotStartedError: If the database has not been started.
        DatabaseOperationError: If the database operation fails.
    """

    @property
    @abstractmethod
    def namespace(self) -> str:
        """The namespace that all of this extension's data is stored under."""

    @abstractmethod
    async def get(self, collection: str, key: str, default: Any = None) -> Any:
        """Returns the value stored under `key` in `collection`, or `default` if the
        entry does not exist.
        """

    @abstractmethod
    async def put(self, collection: str, key: str, value: Any) -> None:
        """Stores a JSON serializable `value`, replacing any existing entry."""

    @abstractmethod
    async def delete(self, collection: str, key: str) -> bool:
        """Deletes an entry. Returns whether the entry existed."""

    @abstractmethod
    async def get_all(
        self, collection: str, key_prefix: str | None = None
    ) -> dict[str, Any]:
        """Returns all entries of a collection ordered by key, optionally limited to
        keys starting with `key_prefix`.
        """

    @abstractmethod
    async def list_collections(self) -> list[str]:
        """Returns the names of this extension's non-empty collections."""

    @abstractmethod
    async def clear_collection(self, collection: str) -> int:
        """Deletes every entry of a collection. Returns the number deleted."""

    @property
    @abstractmethod
    def engine(self) -> AsyncEngine:
        """The raw SQLAlchemy engine, for advanced use only.

        This bypasses the extension store's namespacing and isolation entirely. Prefer
        the store methods above. If you create your own tables, prefix their names with
        your extension's label, never touch tables you did not create, and manage their
        migrations and cleanup yourself.

        Raises:
            DatabaseNotStartedError: If the database has not been started.
        """
