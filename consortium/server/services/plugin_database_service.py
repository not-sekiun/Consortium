from typing import TYPE_CHECKING, Any

from loguru import logger
from sqlalchemy.ext.asyncio import AsyncEngine

from consortium.server.models.logging_models import LoggerType
from consortium.server.utils import log_and_propagate_error_on_service_method

if TYPE_CHECKING:
    from consortium.framework.plugins.base_plugin import BasePlugin
    from consortium.server.services.database_service import DatabaseService


class PluginDatabaseService:
    """A plugin's view of the server's persistent plugin store.

    Available to a plugin as `self.database`. Data is JSON and is organised into named
    collections of key/value entries, similar to an IndexedDB object store. Everything
    is automatically scoped to this plugin's namespace, which is the plugin's `label`,
    so a plugin can neither read nor modify another plugin's data. Data persists across
    server restarts and plugin unloads.

    Raises (from any method):
        PluginStoreInvalidIdentifierError: If a collection name or key is empty or
            longer than 255 characters.
        PluginStoreValueNotSerializableError: If a written value is not valid JSON.
        DatabaseNotStartedError: If the database has not been started.
        DatabaseOperationError: If the database operation fails.
    """

    def __init__(self, plugin: BasePlugin, database_service: DatabaseService) -> None:
        self._plugin = plugin
        self._database_service = database_service
        self._logger = logger.bind(
            logger_name=str(self), logger_type=LoggerType.SERVICE_LOGGER
        )

    def __str__(self) -> str:
        return f"Plugin Database Service ({self._plugin})"

    def __repr__(self) -> str:
        return f"PluginDatabaseService(plugin={self._plugin!r})"

    @property
    def namespace(self) -> str:
        """The namespace that all of this plugin's data is stored under."""
        return self._plugin.label

    @log_and_propagate_error_on_service_method
    async def get(self, collection: str, key: str, default: Any = None) -> Any:
        """Returns the value stored under `key` in `collection`, or `default` if the
        entry does not exist.
        """
        return await self._database_service.plugin_store_get(
            namespace=self.namespace, collection=collection, key=key, default=default
        )

    @log_and_propagate_error_on_service_method
    async def put(self, collection: str, key: str, value: Any) -> None:
        """Stores a JSON serializable `value`, replacing any existing entry."""
        await self._database_service.plugin_store_put(
            namespace=self.namespace, collection=collection, key=key, value=value
        )

    @log_and_propagate_error_on_service_method
    async def delete(self, collection: str, key: str) -> bool:
        """Deletes an entry. Returns whether the entry existed."""
        return await self._database_service.plugin_store_delete(
            namespace=self.namespace, collection=collection, key=key
        )

    @log_and_propagate_error_on_service_method
    async def get_all(
        self, collection: str, key_prefix: str | None = None
    ) -> dict[str, Any]:
        """Returns all entries of a collection ordered by key, optionally limited to
        keys starting with `key_prefix`.
        """
        return await self._database_service.plugin_store_get_all(
            namespace=self.namespace, collection=collection, key_prefix=key_prefix
        )

    @log_and_propagate_error_on_service_method
    async def list_collections(self) -> list[str]:
        """Returns the names of this plugin's non-empty collections."""
        return await self._database_service.plugin_store_list_collections(
            namespace=self.namespace
        )

    @log_and_propagate_error_on_service_method
    async def clear_collection(self, collection: str) -> int:
        """Deletes every entry of a collection. Returns the number deleted."""
        return await self._database_service.plugin_store_clear_collection(
            namespace=self.namespace, collection=collection
        )

    @property
    def engine(self) -> AsyncEngine:
        """The raw SQLAlchemy engine, for advanced use only.

        This bypasses the plugin store's namespacing and isolation entirely. Prefer the
        store methods above. If you create your own tables, prefix their names with
        your plugin's label, never touch tables you did not create, and manage their
        migrations and cleanup yourself.

        Raises:
            DatabaseNotStartedError: If the database has not been started.
        """
        return self._database_service.engine
