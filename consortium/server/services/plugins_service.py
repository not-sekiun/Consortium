import asyncio
import pathlib
import uuid

from loguru import logger

from consortium.framework.plugins.base_plugin import BasePlugin
from consortium.server.models.logging_models import LoggerType
from consortium.server.services.extension_kinds.plugin_kind import PluginKind
from consortium.server.services.extension_registry_services.extension_registry import (
    ExtensionRegistry,
)
from consortium.server.services.extensions_service import ExtensionsService
from consortium.server.utils import log_and_propagate_error_on_service_method


# A typed view over the plugins in the shared extension registry, plus what is specific
# to plugins: starting, stopping, restarting and cancelling one. The extensions service
# is the only thing that loads and unloads extensions; the load, unload and reload
# methods here are temporary delegates to it.
class PluginsService:
    def __init__(
        self,
        extension_registry: ExtensionRegistry,
        plugin_kind: PluginKind,
        extensions_service: ExtensionsService,
    ) -> None:
        self._extension_registry = extension_registry
        self._plugin_kind = plugin_kind
        self._extensions_service = extensions_service
        self._restart_plugin_tasks = set()
        self._logger = logger.bind(
            logger_name=str(self), logger_type=LoggerType.SERVICE_LOGGER
        )
        self._logger.debug("Started Plugins Service")

    def __str__(self):
        return "Plugins Service"

    def __repr__(self):
        return "PluginsService()"

    # Temporary delegate (P3-alt commit 3): removed in commit 4.
    async def load_plugin(
        self,
        plugin: BasePlugin,
        timeout: int | None = 5,
    ) -> BasePlugin:
        """Loads an instantiated plugin, running `on_setup()` and starting it if it autostarts.

        A failed autostart does not undo the load: the plugin stays loaded.

        Args:
            plugin: The plugin instance to load.
            timeout: The maximum number of seconds to wait for the plugin to start when
                it autostarts. When `None`, waits indefinitely. Defaults to 5.

        Returns:
            The loaded plugin instance.

        Raises:
            PluginAlreadyRegisteredError: If a plugin with the same ID is already
                registered.
            DuplicatePluginLabelError: If an extension with the same label is already
                loaded.
            PluginSetupError: If an error occurs while the plugin is setting up.
            PluginStartError: If the plugin autostarts but fails to start.
            PluginFatalError: If the plugin autostarts and an unhandled exception escapes
                its `on_started` hook, leaving the plugin in a fatal state.
        """
        return await self._extensions_service.load_extension(
            loaded=plugin, kind=self._plugin_kind, timeout=timeout
        )

    # Temporary delegate (P3-alt commit 3): removed in commit 4.
    async def load_plugin_from_directory(
        self,
        directory: pathlib.Path,
        ignore_enabled_flag: bool = False,
        timeout: int | None = 5,
    ) -> BasePlugin | None:
        """Loads a plugin from a root directory, registering it and starting it if it autostarts.

        Disabled plugins are skipped unless `ignore_enabled_flag` is `True`. A failed
        autostart does not undo the load: the plugin stays loaded.

        Args:
            directory: Path to the directory containing the plugin project
                files and `manifest.json`.
            ignore_enabled_flag: When `True`, bypasses the `enabled` check in
                the manifest. Defaults to `False`.
            timeout: The maximum number of seconds to wait for the plugin to start when
                it autostarts. When `None`, waits indefinitely. Defaults to 5.

        Returns:
            The loaded plugin, or `None` if the plugin is disabled and the enabled
            check is not overridden.

        Raises:
            PluginLoadingError: If the plugin cannot be found, imported, validated or
                registered (see `ExtensionsService.load_extension_from_directory`).
            PluginSetupError: If an error occurs while the plugin is setting up.
            PluginStartError: If the plugin autostarts but fails to start.
            PluginFatalError: If the plugin autostarts and an unhandled exception escapes
                its `on_started` hook, leaving the plugin in a fatal state.
        """
        return await self._extensions_service.load_extension_from_directory(
            directory=directory,
            kind=self._plugin_kind,
            ignore_enabled=ignore_enabled_flag,
            timeout=timeout,
        )

    # Temporary delegate (P3-alt commit 3): removed in commit 4.
    async def unload_plugin_by_plugin_id(
        self,
        plugin_id: str | uuid.UUID,
        timeout: int | None = 5,
        force_unload: bool = False,
    ) -> None:
        """Stops (if running) and deregisters a loaded plugin by its ID.

        A running plugin is stopped before it is removed from the registry. A plugin
        that does not stop within `timeout` is either forcibly cancelled (when
        `force_unload` is `True`) or causes the unload to fail (when `force_unload` is
        `False`).

        Args:
            plugin_id: The ID of the plugin to unload.
            timeout: The maximum number of seconds to wait for the plugin to stop. When
                `None`, waits indefinitely. Defaults to 5.
            force_unload: When `True`, a plugin that fails to stop cleanly within
                `timeout` is forcibly cancelled and still unloaded. When `False`
                (default), a failure to stop cleanly aborts the unload.

        Raises:
            PluginNotFoundError: If no plugin with the given ID is registered.
            ExtensionHasDependentsError: If another loaded extension depends on the plugin.
            PluginRequiresServerRestartError: If the plugin registered HTTP routes or
                mounts.
            PluginStopError: If the plugin fails to stop and `force_unload` is `False`.
            PluginStopTimeoutError: If the plugin does not stop within `timeout` and
                `force_unload` is `False`.
            PluginFatalError: If an unhandled exception escapes the plugin's `on_stopped`
                hook and `force_unload` is `False`, leaving the plugin in a fatal state.
        """
        plugin = self.get_plugin_by_plugin_id(plugin_id=plugin_id)
        await self._extensions_service.unload_extension(
            label=plugin.label, force=force_unload, timeout=timeout
        )

    # Temporary delegate (P3-alt commit 3): removed in commit 4.
    async def reload_plugin_by_plugin_id(
        self,
        plugin_id: str | uuid.UUID,
        ignore_enabled_flag: bool = False,
        load_timeout: int | None = 5,
        unload_timeout: int | None = 5,
        force_unload: bool = False,
    ) -> BasePlugin | None:
        """Unloads a plugin then reloads it from its original root directory.

        The plugin is stopped and deregistered, then loaded again from the root
        directory it was originally loaded from, starting it again if it autostarts. If the
        plugin is disabled after reload and `ignore_enabled_flag` is `False`, the
        plugin will only be unloaded, not reloaded.

        Args:
            plugin_id: The ID of the plugin to reload.
            ignore_enabled_flag: When `True`, bypasses the `enabled` check in
                the manifest during reload. Defaults to `False`.
            load_timeout: The maximum number of seconds to wait for the plugin to start
                when it autostarts on reload. When `None`, waits indefinitely. Defaults
                to 5.
            unload_timeout: The maximum number of seconds to wait for the plugin to stop
                during unload. When `None`, waits indefinitely. Defaults to 5.
            force_unload: When `True`, a plugin that fails to stop cleanly within
                `unload_timeout` is forcibly cancelled during the unload step. When
                `False` (default), a failure to stop cleanly aborts the reload.

        Returns:
            The reloaded plugin, or `None` if the plugin is disabled and the enabled
            check is not overridden.

        Raises:
            PluginNotFoundError: If no plugin with the given ID is registered.
            ExtensionHasDependentsError: If another loaded extension depends on the plugin.
            PluginRequiresServerRestartError: If the plugin registered HTTP routes or
                mounts.
            PluginStopError: If the plugin fails to stop during unload and
                `force_unload` is `False`.
            PluginStopTimeoutError: If the plugin does not stop within `unload_timeout`
                and `force_unload` is `False`.
            PluginLoadingError: If the plugin cannot be loaded again (see
                `ExtensionsService.load_extension_from_directory`).
            PluginStartError: If the reloaded plugin autostarts but fails to start.
            PluginFatalError: If an unhandled exception escapes the plugin's `on_stopped`
                hook during unload and `force_unload` is `False`, or escapes its
                `on_started` hook when the reloaded plugin autostarts, leaving the plugin
                in a fatal state.
        """
        plugin = self.get_plugin_by_plugin_id(plugin_id=plugin_id)
        return await self._extensions_service.reload_extension(
            label=plugin.label,
            force=force_unload,
            unload_timeout=unload_timeout,
            load_timeout=load_timeout,
            ignore_enabled=ignore_enabled_flag,
        )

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
            PluginNotFoundError: If no plugin with the given ID is registered.
            PluginAlreadyRunningError: If the plugin is already running.
            PluginStartError: If the plugin fails to start.
            PluginFatalError: If an unhandled exception escapes the plugin's `on_started`
                hook, leaving the plugin in a fatal state.
        """
        plugin = self.get_plugin_by_plugin_id(plugin_id=plugin_id)
        await plugin.start()

        if blocking:
            await plugin.wait_until_started()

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
            PluginStopError: If the plugin fails to stop.
            PluginFatalError: If an unhandled exception escapes the plugin's `on_stopped`
                hook, leaving the plugin in a fatal state.
        """
        plugin = self.get_plugin_by_plugin_id(plugin_id=plugin_id)
        await plugin.stop()

        if blocking:
            await plugin.wait_until_stopped()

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
            PluginNotRunningError: If `blocking` is `True` and the plugin is not running
                when the restart attempts to stop it.
            PluginStopError: If `blocking` is `True` and the plugin fails to stop.
            PluginAlreadyRunningError: If `blocking` is `True` and the plugin is already
                running when the restart attempts to start it.
            PluginStartError: If `blocking` is `True` and the plugin fails to start.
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
            task.add_done_callback(
                lambda finished_task: self._restart_plugin_tasks.remove(finished_task),
            )

        plugin = self.get_plugin_by_plugin_id(plugin_id=plugin_id)
        self._logger.debug("Restarted plugin: {!r}", plugin)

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
            PluginFatalError: If an unhandled exception escapes the plugin's
                `on_cancelled` hook, leaving the plugin in a fatal state.
        """
        plugin = self.get_plugin_by_plugin_id(plugin_id=plugin_id)
        await plugin.cancel()

        if blocking:
            await plugin.wait_until_stopped()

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
    def get_plugins_by_label(self, label: str) -> list[BasePlugin]:
        """Returns all loaded plugins with the given label.

        Labels are unique across every kind of extension, so this is empty or has one
        plugin.

        Args:
            label: The label to filter by.

        Returns:
            All loaded plugins whose label matches. Empty if none match.
        """
        return [
            plugin
            for plugin in self._extension_registry.get_extensions(self._plugin_kind)
            if plugin.label == label
        ]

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
