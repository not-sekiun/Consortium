import asyncio
import uuid

from loguru import logger

from consortium.framework.plugins.base_plugin import BasePlugin
from consortium.server.exceptions.service_exceptions.plugins_service_exceptions import (
    PluginNotFoundError,
)
from consortium.server.models.logging_models import LoggerType
from consortium.server.services.extensions.extension_registry import (
    ExtensionRegistry,
)
from consortium.server.services.extensions.kinds.plugin_kind import PluginKind
from consortium.server.utils.error_utils import (
    log_and_propagate_error_on_service_method,
)


# A typed view over the plugins in the shared extension registry, plus what is specific
# to plugins: starting, stopping, restarting and cancelling one. The extensions service
# is the only thing that loads and unloads extensions.
class PluginsService:
    def __init__(
        self,
        extension_registry: ExtensionRegistry,
        plugin_kind: PluginKind,
    ) -> None:
        self._extension_registry = extension_registry
        self._plugin_kind = plugin_kind
        self._restart_plugin_tasks = set()
        self._logger = logger.bind(
            logger_name=str(self), logger_type=LoggerType.SERVICE_LOGGER
        )
        self._logger.debug("Started Plugins Service")

    def __str__(self):
        return "Plugins Service"

    def __repr__(self):
        return "PluginsService()"

    @log_and_propagate_error_on_service_method
    async def start_plugin_by_plugin_id(
        self,
        plugin_id: str | uuid.UUID,
        blocking: bool = False,
    ) -> None:
        """Starts a loaded plugin by its ID.

        Args:
            plugin_id: The ID of the plugin to start.
            blocking: When `True`, blocks until the plugin has finished starting. When
                `False` (default), returns immediately after starting the plugin.

        Raises:
            ExtensionsServiceShuttingDownError: If the server is shutting down.
            PluginNotFoundError: If no plugin with the given ID is registered.
            PluginAlreadyRunningError: If the plugin is already running.
            PluginStartError: If the plugin fails to start, does not start within 30
                seconds, or is being unloaded.
            PluginFatalError: If an unhandled exception escapes the plugin's `on_started`
                hook, leaving the plugin in a fatal state.
        """
        self._extension_registry.ensure_open()
        plugin = self.get_plugin_by_plugin_id(plugin_id=plugin_id)
        await plugin._start_within_time_limit(blocking=blocking)

        self._logger.debug("Started plugin: {!r}", plugin)

    @log_and_propagate_error_on_service_method
    async def stop_plugin_by_plugin_id(
        self,
        plugin_id: str | uuid.UUID,
        blocking: bool = False,
    ) -> None:
        """Stops a loaded plugin by its ID.

        Args:
            plugin_id: The ID of the plugin to stop.
            blocking: When `True`, blocks until the plugin has finished stopping. When
                `False` (default), returns immediately after stopping the plugin.

        Raises:
            PluginNotFoundError: If no plugin with the given ID is registered.
            PluginNotRunningError: If the plugin is not running.
            PluginStopError: If the plugin fails to stop, or does not
                stop within 30 seconds.
            PluginFatalError: If an unhandled exception escapes the plugin's `on_stopped`
                hook, leaving the plugin in a fatal state.
        """
        plugin = self.get_plugin_by_plugin_id(plugin_id=plugin_id)
        await plugin._stop_within_time_limit(blocking=blocking)

        self._logger.debug("Stopped plugin: {!r}", plugin)

    @log_and_propagate_error_on_service_method
    async def restart_plugin_by_plugin_id(
        self,
        plugin_id: str | uuid.UUID,
        blocking: bool = False,
    ) -> None:
        """Restarts a loaded plugin by its ID, stopping it and then starting it again.

        When `blocking` is `False`, the stop-then-start sequence runs in a background
        task, so any error raised while stopping or starting the plugin is not
        propagated to the caller.

        Args:
            plugin_id: The ID of the plugin to restart.
            blocking: When `True`, blocks until the plugin has stopped and started
                again. When `False` (default), schedules the restart in the background
                and returns immediately.

        Raises:
            PluginNotFoundError: If no plugin with the given ID is registered.
            ExtensionsServiceShuttingDownError: If `blocking` is `True` and the server
                begins shutting down before the plugin is started again.
            PluginNotRunningError: If `blocking` is `True` and the plugin is not running
                when the restart attempts to stop it.
            PluginStopError: If `blocking` is `True` and the plugin fails to stop.
            PluginAlreadyRunningError: If `blocking` is `True` and the plugin is already
                running when the restart attempts to start it.
            PluginStartError: If `blocking` is `True` and the plugin fails to start, or
                is being unloaded.
            PluginFatalError: If `blocking` is `True` and an unhandled exception escapes
                the plugin's `on_stopped` or `on_started` hook, leaving the plugin in a
                fatal state.
        """

        async def _restart_plugin():
            # Block and wait for the plugin to stop before immediately starting again.
            await self.stop_plugin_by_plugin_id(plugin_id=plugin_id, blocking=True)
            await self.start_plugin_by_plugin_id(plugin_id=plugin_id, blocking=True)

        if blocking:
            await _restart_plugin()
        else:
            task = asyncio.create_task(_restart_plugin())
            self._restart_plugin_tasks.add(task)
            task.add_done_callback(self._finish_background_restart)

        plugin = self.get_plugin_by_plugin_id(plugin_id=plugin_id)
        self._logger.debug("Restarted plugin: {!r}", plugin)

    def _finish_background_restart(self, task: asyncio.Task) -> None:
        self._restart_plugin_tasks.remove(task)
        # The failure was logged where it happened. Reading it here keeps asyncio from
        # reporting it again.
        if not task.cancelled():
            task.exception()

    @log_and_propagate_error_on_service_method
    async def cancel_plugin_by_plugin_id(
        self,
        plugin_id: str | uuid.UUID,
        blocking: bool = False,
    ) -> None:
        """Cancels a loaded plugin by its ID.

        Args:
            plugin_id: The ID of the plugin to cancel.
            blocking: When `True`, blocks until the plugin has been cancelled. When
                `False` (default), returns immediately after cancelling the plugin.

        Raises:
            PluginNotFoundError: If no plugin with the given ID is registered.
            PluginNotRunningError: If the plugin is not running.
            PluginStopError: If the plugin does not end within 30 seconds of being
                cancelled.
            PluginFatalError: If an unhandled exception escapes the plugin's
                `on_cancelled` hook, leaving the plugin in a fatal state.
        """
        plugin = self.get_plugin_by_plugin_id(plugin_id=plugin_id)
        await plugin._cancel_within_time_limit(blocking=blocking)

        self._logger.debug("Cancelled plugin: {!r}", plugin)

    @log_and_propagate_error_on_service_method
    def get_plugin_by_plugin_id(self, plugin_id: str | uuid.UUID) -> BasePlugin:
        """Returns a loaded plugin by its ID.

        Args:
            plugin_id: The ID of the plugin to retrieve.

        Returns:
            The requested plugin.

        Raises:
            PluginNotFoundError: If no plugin with the given ID is registered.
        """
        plugin = self._extension_registry.get_extension_by_id(
            self._plugin_kind, plugin_id
        )
        self._logger.debug("Retrieved plugin: {!r}", plugin)
        return plugin

    @log_and_propagate_error_on_service_method
    def get_plugin_by_label(self, label: str) -> BasePlugin:
        """Returns the loaded plugin with the given label.

        Labels are unique across every kind of extension, so at most one plugin has a
        label. A label that belongs to an extension of another kind is not found.

        Args:
            label: The label of the plugin to retrieve.

        Returns:
            The requested plugin.

        Raises:
            PluginNotFoundError: If no loaded plugin has the given label. The error's
                message names the label where it would name an ID.
        """
        for plugin in self._extension_registry.get_extensions(self._plugin_kind):
            if plugin.label == label:
                self._logger.debug("Retrieved plugin: {!r}", plugin)
                return plugin
        raise PluginNotFoundError(extension_id=label)

    @log_and_propagate_error_on_service_method
    def get_all_plugins(self) -> list[BasePlugin]:
        """Returns a list of all plugins loaded in the service.

        Returns:
            A list of all plugins loaded in the service.
        """
        plugins = self._extension_registry.get_extensions(self._plugin_kind)
        self._logger.debug(
            "Retrieved all plugins ({} plugin(s) retrieved)",
            len(plugins),
        )
        return plugins
