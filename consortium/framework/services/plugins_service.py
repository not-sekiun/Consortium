import uuid
from abc import abstractmethod
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from consortium.framework.plugins.base_plugin import BasePlugin


class PluginsServiceProtocol(Protocol):
    """Gives access to the loaded plugins, and starts and stops them."""

    @abstractmethod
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
            PluginFatalError: If an unhandled exception escapes the plugin's
                `on_started` hook, leaving the plugin in a fatal state.
        """

    @abstractmethod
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
                stop within its time limit.
            PluginFatalError: If an unhandled exception escapes the plugin's
                `on_stopped` hook, leaving the plugin in a fatal state.
        """

    @abstractmethod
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

    @abstractmethod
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
            PluginNotRunningError: If the plugin is not running, and its last run has
                ended.
            PluginStopError: If the plugin does not end within its time limit of being
                cancelled.
            PluginFatalError: If an unhandled exception escapes the plugin's
                `on_cancelled` hook, leaving the plugin in a fatal state.
        """

    @abstractmethod
    def get_plugin_by_plugin_id(self, plugin_id: str | uuid.UUID) -> BasePlugin:
        """Returns a loaded plugin by its ID.

        Args:
            plugin_id: The ID of the plugin to retrieve.

        Returns:
            The requested plugin.

        Raises:
            PluginNotFoundError: If no plugin with the given ID is registered.
        """

    @abstractmethod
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

    @abstractmethod
    def get_all_plugins(self) -> list[BasePlugin]:
        """Returns a list of all plugins loaded in the service.

        Returns:
            A list of all plugins loaded in the service.
        """
