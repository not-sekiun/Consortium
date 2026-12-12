import asyncio
import uuid
from collections.abc import Sequence

from loguru import logger as default_logger

from consortium.api.models.enums import State
from consortium.framework._core.framework_exceptions.plugins_framework_exceptions import (
    PluginsFrameworkError,
)
from consortium.framework.plugins.base_plugin import BasePlugin
from consortium.framework.signal_exceptions import (
    plugins_signal_exceptions as plugins_signal_excs,
)
from consortium.server.exceptions.service_exceptions.plugins_service_exceptions import (
    ConflictingPluginLabelError,
    DuplicatePluginLabelError,
    ExtensionDependencyNotFoundError,
    IncompatibleExtensionDependencyVersionError,
    IncompatiblePluginFrameworkVersionError,
    IncompatibleThirdPartyDependencyVersionError,
    InternalPluginError,
    InvalidPluginManifestFileJSONError,
    InvalidPluginManifestFileSchemaError,
    InvalidPluginPyProjectFileDependencyError,
    InvalidPluginPyProjectFileTOMLError,
    PluginAlreadyRegisteredError,
    PluginDependencyCycleError,
    PluginDependsOnInvalidExtensionDependencyError,
    PluginEntryPointModuleNotFoundError,
    PluginInterfaceError,
    PluginManifestFileNotFoundError,
    PluginNotFoundError,
    PluginRequiresServerRestartError,
    PluginSetupError,
    PluginStopTimeoutError,
    PluginSymbolNotFoundError,
    PluginTeardownError,
    ThirdPartyDependencyNotFoundError,
)
from consortium.server.services.app_service import AppService
from consortium.server.services.extension_kinds.extension_kind import (
    ExtensionKind,
    ExtensionLoadingExceptions,
)
from consortium.server.services.plugin_service_binding import bind_plugin_services
from consortium.server.services.plugin_store_service import PluginStoreService


class PluginKind(ExtensionKind[BasePlugin, BasePlugin]):
    manifest_type = "plugin"
    entry_point_type = BasePlugin
    framework_error = PluginsFrameworkError
    # Raise plugin exceptions directly from the shared loader/registry pipeline instead
    # of raising generic extension exceptions and remapping them downstream.
    exceptions = ExtensionLoadingExceptions(
        manifest_file_not_found=PluginManifestFileNotFoundError,
        invalid_manifest_file_json=InvalidPluginManifestFileJSONError,
        invalid_manifest_file_schema=InvalidPluginManifestFileSchemaError,
        invalid_pyproject_file_toml=InvalidPluginPyProjectFileTOMLError,
        invalid_pyproject_file_dependency=InvalidPluginPyProjectFileDependencyError,
        third_party_dependency_not_found=ThirdPartyDependencyNotFoundError,
        incompatible_third_party_dependency_version=IncompatibleThirdPartyDependencyVersionError,
        entry_point_module_not_found=PluginEntryPointModuleNotFoundError,
        symbol_not_found=PluginSymbolNotFoundError,
        interface_error=PluginInterfaceError,
        internal_error=InternalPluginError,
        incompatible_framework_version=IncompatiblePluginFrameworkVersionError,
        extension_dependency_not_found=ExtensionDependencyNotFoundError,
        incompatible_extension_dependency_version=IncompatibleExtensionDependencyVersionError,
        depends_on_invalid_extension_dependency=PluginDependsOnInvalidExtensionDependencyError,
        dependency_cycle=PluginDependencyCycleError,
        conflicting_label=ConflictingPluginLabelError,
        not_found=PluginNotFoundError,
        already_registered=PluginAlreadyRegisteredError,
        duplicate_label=DuplicatePluginLabelError,
    )

    def __init__(
        self,
        app_service: AppService,
        plugin_store_service: PluginStoreService,
    ) -> None:
        self._app_service = app_service
        self._plugin_store_service = plugin_store_service

    def get_id(self, loaded: BasePlugin) -> uuid.UUID:
        return loaded.plugin_id

    def assemble(self, entry: BasePlugin) -> BasePlugin:
        bind_plugin_services(
            plugin=entry,
            app_service=self._app_service,
            plugin_store_service=self._plugin_store_service,
        )
        return entry

    async def on_register(
        self,
        loaded: BasePlugin,
        context: dict,
        registered: Sequence[BasePlugin],
    ) -> BasePlugin:
        bind_plugin_services(
            plugin=loaded,
            app_service=self._app_service,
            plugin_store_service=self._plugin_store_service,
        )

        try:
            await loaded.on_setup()
        except plugins_signal_excs.PluginSetupError as exc:
            raise PluginSetupError(
                plugin_str=str(loaded),
                error_message=exc.message,
                detail=exc.detail,
            ) from None
        except Exception as exc:
            raise PluginSetupError(
                plugin_str=str(loaded),
                error_message=(
                    f"An unhandled exception was raised while setting up. "
                    f"{type(exc).__name__}: {exc}"
                ),
                detail={"type": type(exc).__name__, "message": str(exc)},
            ) from exc

        timeout = context["timeout"]
        if loaded.autostart:
            try:
                await asyncio.wait_for(loaded.start(), timeout=timeout)
            except Exception:
                # Roll back setup if autostart fails, since the plugin is not
                # added to the registry and will not go through unload later.
                try:
                    await loaded.on_teardown()
                except Exception as teardown_exc:
                    default_logger.opt(exception=teardown_exc).error(
                        "Failed to tear down plugin {} after autostart failure.",
                        loaded,
                    )
                raise
        return loaded

    async def on_unregister(
        self,
        loaded: BasePlugin,
        context: dict,
    ) -> BasePlugin:
        if self._app_service.has_registered_owner(plugin_id=loaded.plugin_id):
            raise PluginRequiresServerRestartError(plugin_str=str(loaded))

        timeout = context["timeout"]
        force_unload = context["force_unload"]
        logger = context["logger"]

        if loaded.status.state == State.RUNNING:

            async def _wait_for_plugin_running_state_change() -> None:
                while loaded.status.state == State.RUNNING:
                    await asyncio.sleep(1)

            # No CancelledError handler here: `asyncio.wait_for` times this out by
            # cancelling it, and only turns that into TimeoutError if the cancellation
            # propagates. Swallowing it made a stop that never finished look successful,
            # so the plugin was unloaded without `force_unload`.
            async def _stop_plugin() -> None:
                await loaded.stop()
                # Ensure that the stop plugin event has been set before proceeding to
                # wait on the timeout.
                await loaded.stop_event.wait()
                await _wait_for_plugin_running_state_change()

            # `force_unload` means the plugin leaves the registry whatever happens, so the
            # forced cancellation must never be able to abort the unload it is meant to
            # guarantee. Two things can go wrong here and both used to escape:
            #
            # `cancel()` only accepts a RUNNING plugin, and by the time a stop has failed the
            # plugin usually is not one. A stop that timed out inside `on_stopped` leaves it
            # STOPPING and a stop that raised an unhandled exception leaves it FATAL; only a
            # signalled refusal rolls back to RUNNING. In the other two cases the plugin is
            # already off its runtime path, so there is nothing left to cancel and the guard
            # skips it rather than raising PluginNotRunningError.
            #
            # A cancellation that is attempted can still fail on its own terms, since a
            # plugin's `on_cancelled` hook can raise and take the plugin fatal. That is logged
            # and swallowed for the same reason: the unload still has to finish.
            async def _force_cancel_plugin() -> None:
                if loaded.status.state is not State.RUNNING:
                    return
                try:
                    await loaded.cancel()
                except Exception as exc:
                    logger.opt(exception=exc).error(
                        f"Failed to cancel plugin {loaded} while forcing its unload. "
                        f"Unloading it regardless.",
                    )

            try:
                await asyncio.wait_for(_stop_plugin(), timeout=timeout)
            except TimeoutError:
                if not force_unload:
                    raise PluginStopTimeoutError(plugin_str=str(loaded)) from None
                logger.warning(
                    f"Forcing plugin cancellation for plugin {loaded} because "
                    f"its timeout exceeded the specified duration: {timeout} "
                    f"second(s)",
                )
                await _force_cancel_plugin()
            except Exception as exc:
                if not force_unload:
                    raise exc
                logger.error(
                    f"An error occurred while stopping plugin {loaded}. "
                    f"Forcing plugin cancellation. Error: {exc}",
                )
                await _force_cancel_plugin()

        try:
            await loaded.on_teardown()
        except plugins_signal_excs.PluginTeardownError as exc:
            if not force_unload:
                raise PluginTeardownError(
                    plugin_str=str(loaded),
                    error_message=exc.message,
                    detail=exc.detail,
                ) from None
            logger.opt(exception=exc).error(
                f"Failed to tear down plugin {loaded} while forcing its unload. "
                f"Unloading it regardless.",
            )
        except Exception as exc:
            if not force_unload:
                raise PluginTeardownError(
                    plugin_str=str(loaded),
                    error_message=(
                        f"An unhandled exception was raised while tearing down. "
                        f"{type(exc).__name__}: {exc}"
                    ),
                    detail={"type": type(exc).__name__, "message": str(exc)},
                ) from exc
            logger.opt(exception=exc).error(
                f"Failed to tear down plugin {loaded} while forcing its unload. "
                f"Unloading it regardless.",
            )

        return loaded
