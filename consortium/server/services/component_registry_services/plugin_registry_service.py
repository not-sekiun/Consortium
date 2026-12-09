import asyncio
import pathlib
import uuid

from loguru import logger as default_logger

from consortium.framework._core.components.component_status import State
from consortium.framework.plugins.base_plugin import BasePlugin
from consortium.framework.signal_exceptions import (
    plugins_signal_exceptions as plugins_signal_excs,
)
from consortium.server.exceptions.service_exceptions.plugins_service_exceptions import (
    PluginLoadingError,
    PluginRequiresServerRestartError,
    PluginSetupError,
    PluginStopTimeoutError,
    PluginTeardownError,
)
from consortium.server.services.app_service import AppService
from consortium.server.services.component_loader_services.plugin_loader_service import (
    PluginLoaderService,
)
from consortium.server.services.component_registry_services.component_registry_service import (
    ComponentRegistryService,
)
from consortium.server.services.plugin_service_binding import bind_plugin_services
from consortium.server.services.plugin_store_service import PluginStoreService


class PluginRegistryService(
    ComponentRegistryService[BasePlugin, PluginLoadingError],
):
    def __init__(
        self,
        app_service: AppService,
        plugin_store_service: PluginStoreService,
        component_loader_service: PluginLoaderService,
        component_framework_directory: pathlib.Path,
    ) -> None:
        super().__init__(component_loader_service, component_framework_directory)
        self._app_service = app_service
        self._plugin_store_service = plugin_store_service

    def _get_component_id(self, component: BasePlugin) -> uuid.UUID:
        return component.plugin_id

    async def _component_load_procedure(
        self,
        component: BasePlugin,
        context: dict,
    ) -> BasePlugin:
        bind_plugin_services(
            plugin=component,
            app_service=self._app_service,
            plugin_store_service=self._plugin_store_service,
        )

        try:
            await component.on_setup()
        except plugins_signal_excs.PluginSetupError as exc:
            raise PluginSetupError(
                plugin_str=str(component),
                error_message=exc.message,
                detail=exc.detail,
            ) from None
        except Exception as exc:
            raise PluginSetupError(
                plugin_str=str(component),
                error_message=(
                    f"An unhandled exception was raised while setting up. "
                    f"{type(exc).__name__}: {exc}"
                ),
                detail={"type": type(exc).__name__, "message": str(exc)},
            ) from exc

        timeout = context["timeout"]
        if component.autostart:
            try:
                await asyncio.wait_for(component.start(), timeout=timeout)
            except Exception:
                # Roll back setup if autostart fails, since the plugin is not
                # added to the registry and will not go through unload later.
                try:
                    await component.on_teardown()
                except Exception as teardown_exc:
                    default_logger.opt(exception=teardown_exc).error(
                        "Failed to tear down plugin {} after autostart failure.",
                        component,
                    )
                raise
        return component

    async def _component_unload_procedure(
        self,
        component: BasePlugin,
        context: dict,
    ) -> BasePlugin:
        if self._app_service.has_registered_owner(plugin_id=component.plugin_id):
            raise PluginRequiresServerRestartError(plugin_str=str(component))

        timeout = context["timeout"]
        force_unload = context["force_unload"]
        logger = context["logger"]

        if component.status.state == State.RUNNING:

            async def _wait_for_plugin_running_state_change() -> None:
                while component.status.state == State.RUNNING:
                    await asyncio.sleep(1)

            # No CancelledError handler here: `asyncio.wait_for` times this out by
            # cancelling it, and only turns that into TimeoutError if the cancellation
            # propagates. Swallowing it made a stop that never finished look successful,
            # so the plugin was unloaded without `force_unload`.
            async def _stop_plugin() -> None:
                await component.stop()
                # Ensure that the stop plugin event has been set before proceeding to
                # wait on the timeout.
                await component.stop_event.wait()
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
                if component.status.state is not State.RUNNING:
                    return
                try:
                    await component.cancel()
                except Exception as exc:
                    logger.opt(exception=exc).error(
                        f"Failed to cancel plugin {component} while forcing its unload. "
                        f"Unloading it regardless.",
                    )

            try:
                await asyncio.wait_for(_stop_plugin(), timeout=timeout)
            except TimeoutError:
                if not force_unload:
                    raise PluginStopTimeoutError(plugin_str=str(component)) from None
                logger.warning(
                    f"Forcing plugin cancellation for plugin {component} because "
                    f"its timeout exceeded the specified duration: {timeout} "
                    f"second(s)",
                )
                await _force_cancel_plugin()
            except Exception as exc:
                if not force_unload:
                    raise exc
                logger.error(
                    f"An error occurred while stopping plugin {component}. "
                    f"Forcing plugin cancellation. Error: {exc}",
                )
                await _force_cancel_plugin()

        try:
            await component.on_teardown()
        except plugins_signal_excs.PluginTeardownError as exc:
            if not force_unload:
                raise PluginTeardownError(
                    plugin_str=str(component),
                    error_message=exc.message,
                    detail=exc.detail,
                ) from None
            logger.opt(exception=exc).error(
                f"Failed to tear down plugin {component} while forcing its unload. "
                f"Unloading it regardless.",
            )
        except Exception as exc:
            if not force_unload:
                raise PluginTeardownError(
                    plugin_str=str(component),
                    error_message=(
                        f"An unhandled exception was raised while tearing down. "
                        f"{type(exc).__name__}: {exc}"
                    ),
                    detail={"type": type(exc).__name__, "message": str(exc)},
                ) from exc
            logger.opt(exception=exc).error(
                f"Failed to tear down plugin {component} while forcing its unload. "
                f"Unloading it regardless.",
            )

        return component
