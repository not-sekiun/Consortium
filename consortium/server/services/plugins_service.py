import asyncio
import uuid

from loguru import logger

from consortium.framework._core.logger_type import LoggerType
from consortium.framework.plugins.base_plugin import BasePlugin
from consortium.framework.service_exceptions.plugins_service_exceptions import (
    PluginNotFoundError,
)
from consortium.framework.services.plugins_service import (
    PluginsServiceProtocol,
)
from consortium.server.models.server_models import ExtensionTimeoutsConfigModel
from consortium.server.services.extensions.extension_registry import (
    ExtensionRegistry,
)
from consortium.server.services.extensions.kinds.plugin_kind import PluginKind
from consortium.server.utils.error_utils import (
    log_and_propagate_error_on_service_method,
)
from consortium.server.utils.runnable_utils import (
    cancel_within_time_limit,
    start_within_time_limit,
    stop_within_time_limit,
)


# A typed view over the plugins in the shared extension registry, plus what is specific
# to plugins: starting, stopping, restarting and cancelling one. The extensions service
# is the only thing that loads and unloads extensions.
class PluginsService(PluginsServiceProtocol):
    def __init__(
        self,
        extension_registry: ExtensionRegistry,
        plugin_kind: PluginKind,
        extension_timeouts: ExtensionTimeoutsConfigModel,
    ) -> None:
        self._extension_registry = extension_registry
        self._plugin_kind = plugin_kind
        self._extension_timeouts = extension_timeouts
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
        self._extension_registry.ensure_open()
        plugin = self.get_plugin_by_plugin_id(plugin_id=plugin_id)
        await start_within_time_limit(
            runnable=plugin, blocking=blocking, timeout=self._extension_timeouts.start
        )

        self._logger.debug("Started plugin: {!r}", plugin)

    @log_and_propagate_error_on_service_method
    async def stop_plugin_by_plugin_id(
        self,
        plugin_id: str | uuid.UUID,
        blocking: bool = False,
    ) -> None:
        plugin = self.get_plugin_by_plugin_id(plugin_id=plugin_id)
        await stop_within_time_limit(
            runnable=plugin, blocking=blocking, timeout=self._extension_timeouts.stop
        )

        self._logger.debug("Stopped plugin: {!r}", plugin)

    @log_and_propagate_error_on_service_method
    async def restart_plugin_by_plugin_id(
        self,
        plugin_id: str | uuid.UUID,
        blocking: bool = False,
    ) -> None:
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
        plugin = self.get_plugin_by_plugin_id(plugin_id=plugin_id)
        await cancel_within_time_limit(
            runnable=plugin, blocking=blocking, timeout=self._extension_timeouts.cancel
        )

        self._logger.debug("Cancelled plugin: {!r}", plugin)

    @log_and_propagate_error_on_service_method
    def get_plugin_by_plugin_id(self, plugin_id: str | uuid.UUID) -> BasePlugin:
        plugin = self._extension_registry.get_extension_by_id(
            self._plugin_kind, plugin_id
        )
        self._logger.debug("Retrieved plugin: {!r}", plugin)
        return plugin

    @log_and_propagate_error_on_service_method
    def get_plugin_by_label(self, label: str) -> BasePlugin:
        for plugin in self._extension_registry.get_extensions(self._plugin_kind):
            if plugin.label == label:
                self._logger.debug("Retrieved plugin: {!r}", plugin)
                return plugin
        raise PluginNotFoundError(extension_id=label)

    @log_and_propagate_error_on_service_method
    def get_all_plugins(self) -> list[BasePlugin]:
        plugins = self._extension_registry.get_extensions(self._plugin_kind)
        self._logger.debug(
            "Retrieved all plugins ({} plugin(s) retrieved)",
            len(plugins),
        )
        return plugins
