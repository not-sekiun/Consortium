import json
from typing import TYPE_CHECKING, Any

from loguru import logger

from consortium.server.database.database_models import (
    PLUGIN_STORE_IDENTIFIER_MAX_LENGTH,
)
from consortium.server.database.plugin_store_database import (
    MISSING,
    PluginStoreDatabase,
)
from consortium.server.exceptions.infrastructure_exceptions.database_exceptions import (
    BaseDatabaseError,
)
from consortium.server.exceptions.service_exceptions.database_service_exceptions import (
    DatabaseOperationError,
    PluginStoreInvalidIdentifierError,
    PluginStoreValueNotSerializableError,
)
from consortium.server.models.logging_models import LoggerType
from consortium.server.services.database_service import DatabaseService
from consortium.server.utils import log_and_propagate_error_on_service_method

if TYPE_CHECKING:
    from consortium.server.services.plugin_database_service import (
        PluginDatabaseService,
    )


def _validate_identifier(name: str, value: object) -> None:
    if (
        not isinstance(value, str)
        or not value
        or len(value) > PLUGIN_STORE_IDENTIFIER_MAX_LENGTH
    ):
        raise PluginStoreInvalidIdentifierError(
            message=(
                f"The plugin store {name} must be a non-empty string of at most "
                f"{PLUGIN_STORE_IDENTIFIER_MAX_LENGTH} characters."
            )
        )


def _validate_address(namespace: str, collection: str, key: str) -> None:
    _validate_identifier("namespace", namespace)
    _validate_identifier("collection", collection)
    _validate_identifier("key", key)


def _validate_value(value: object) -> None:
    try:
        json.dumps(value, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise PluginStoreValueNotSerializableError(
            message=f"The value cannot be stored because it is not valid JSON: {exc}"
        ) from None


class PluginStoreService:
    """Server-wide service for the plugin store built on the server's database.

    The plugin store is a shared, persistent store for plugins. Values are JSON and are
    addressed by (namespace, collection, key), much like an IndexedDB object store.
    This service performs validation, error translation and logging on top of the
    `PluginStoreDatabase` persistence layer.

    Plugins must not receive this service. They get a `PluginDatabaseService` from
    `for_plugin`, which is bound to a single namespace chosen by the server.
    """

    def __init__(self, database_service: DatabaseService) -> None:
        self._database_service = database_service
        self._store = PluginStoreDatabase(
            session_factory=database_service.session_factory
        )
        self._logger = logger.bind(
            logger_name=str(self), logger_type=LoggerType.SERVICE_LOGGER
        )
        self._logger.debug("Started {}", self)

    def __str__(self) -> str:
        return "Plugin Store Service"

    def __repr__(self) -> str:
        return "PluginStoreService()"

    def for_plugin(self, plugin_label: str) -> PluginDatabaseService:
        """Returns a handle bound to `plugin_id` as its namespace.

        Raises:
            PluginStoreInvalidIdentifierError: If `plugin_id` is not a valid identifier.
        """
        from consortium.server.services.plugin_database_service import (
            PluginDatabaseService,
        )

        _validate_identifier("namespace", plugin_label)
        return PluginDatabaseService(
            namespace=plugin_label,
            store=self,
            database_service=self._database_service,
        )

    async def _run_store_operation(self, operation):
        # A database that has not been started raises `DatabaseNotStartedError` from
        # the session factory, which is intentionally propagated unchanged.
        try:
            return await operation
        except BaseDatabaseError as exc:
            raise DatabaseOperationError(message=exc.message) from exc

    # --- Server-only operations, not exposed to plugins ---

    @log_and_propagate_error_on_service_method
    async def delete_namespace(self, namespace: str) -> int:
        """Deletes all of a plugin's stored data. Returns the number of entries
        deleted.

        Plugin data otherwise persists across restarts and plugin unloads, so this is
        how a plugin's data is removed permanently.
        """
        _validate_identifier("namespace", namespace)
        return await self._run_store_operation(self._store.delete_namespace(namespace))

    @log_and_propagate_error_on_service_method
    async def list_namespaces(self) -> list[str]:
        """Returns the names of every non-empty namespace."""
        return await self._run_store_operation(self._store.list_namespaces())

    # --- Namespace-taking primitives used by the scoped handles ---

    @log_and_propagate_error_on_service_method
    async def get(
        self, namespace: str, collection: str, key: str, default: Any = None
    ) -> Any:
        """Returns the value stored under `key`, or `default` if there is none."""
        _validate_address(namespace, collection, key)
        value = await self._run_store_operation(
            self._store.get(namespace, collection, key)
        )
        return default if value is MISSING else value

    @log_and_propagate_error_on_service_method
    async def put(self, namespace: str, collection: str, key: str, value: Any) -> None:
        """Stores a JSON serializable `value` under `key`, replacing any existing one."""
        _validate_address(namespace, collection, key)
        _validate_value(value)
        await self._run_store_operation(
            self._store.put(namespace, collection, key, value)
        )

    @log_and_propagate_error_on_service_method
    async def delete(self, namespace: str, collection: str, key: str) -> bool:
        """Deletes the entry under `key`. Returns whether an entry existed."""
        _validate_address(namespace, collection, key)
        return await self._run_store_operation(
            self._store.delete(namespace, collection, key)
        )

    @log_and_propagate_error_on_service_method
    async def get_all(
        self, namespace: str, collection: str, key_prefix: str | None = None
    ) -> dict[str, Any]:
        """Returns every entry in a collection as a dict ordered by key, optionally
        restricted to keys starting with `key_prefix`.
        """
        _validate_identifier("namespace", namespace)
        _validate_identifier("collection", collection)
        if key_prefix is not None and not isinstance(key_prefix, str):
            raise PluginStoreInvalidIdentifierError(
                message="The plugin store key prefix must be a string or None."
            )
        return await self._run_store_operation(
            self._store.get_all(namespace, collection, key_prefix)
        )

    @log_and_propagate_error_on_service_method
    async def list_collections(self, namespace: str) -> list[str]:
        """Returns the names of the namespace's non-empty collections."""
        _validate_identifier("namespace", namespace)
        return await self._run_store_operation(self._store.list_collections(namespace))

    @log_and_propagate_error_on_service_method
    async def clear_collection(self, namespace: str, collection: str) -> int:
        """Deletes every entry in a collection. Returns the number deleted."""
        _validate_identifier("namespace", namespace)
        _validate_identifier("collection", collection)
        return await self._run_store_operation(
            self._store.clear_collection(namespace, collection)
        )
