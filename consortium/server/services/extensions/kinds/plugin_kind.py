import asyncio
import uuid
from collections.abc import Sequence

from loguru import logger as default_logger

from consortium.api.models.enums import State
from consortium.framework.framework_exceptions.extensions_framework_exceptions import (
    ExtensionConfigurationError,
)
from consortium.framework.framework_exceptions.plugins_framework_exceptions import (
    PluginsFrameworkError,
)
from consortium.framework.plugins.base_plugin import BasePlugin
from consortium.framework.service_exceptions.plugins_service_exceptions import (
    PluginNotFoundError,
    PluginSetupError,
    PluginStopTimeoutError,
    PluginTeardownError,
)
from consortium.framework.signal_exceptions import (
    plugins_signal_exceptions as plugins_signal_excs,
)
from consortium.server.models.server_models import ExtensionTimeoutsConfigModel
from consortium.server.services.extensions.kinds.extension_kind import (
    ExtensionKind,
)
from consortium.server.utils.background_task_utils import (
    TaskInterruptedError,
    run_with_time_limit,
)


class PluginKind(ExtensionKind[BasePlugin]):
    manifest_type = "plugin"
    entry_point_type = BasePlugin
    # `ExtensionConfigurationError` is every kind's metadata error (a bad label, version,
    # ...), which no kind-specific base covers.
    framework_error = (PluginsFrameworkError, ExtensionConfigurationError)
    # What the registry raises when no extension of this kind has the ID asked for.
    not_found = PluginNotFoundError

    def __init__(self, extension_timeouts: ExtensionTimeoutsConfigModel) -> None:
        self._extension_timeouts = extension_timeouts

    def get_id(self, loaded: BasePlugin) -> uuid.UUID:
        return loaded.plugin_id

    async def on_register(
        self,
        loaded: BasePlugin,
        context: dict,
        registered: Sequence[BasePlugin],
    ) -> BasePlugin:
        # The same instance can be loaded again after it was unloaded.
        loaded._is_unloaded = False
        try:
            await run_with_time_limit(
                coroutine=loaded.on_setup(), timeout=self._extension_timeouts.setup
            )
        except plugins_signal_excs.PluginSetupError as exc:
            raise PluginSetupError(
                plugin_str=str(loaded),
                error_message=exc.message,
                detail=exc.detail,
            ) from None
        except TaskInterruptedError as exc:
            # Rolled back like the cancelled setup below.
            await self._roll_back(loaded, "setup was interrupted")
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
        except BaseException:
            # A cancelled setup (or anything else that is not an `Exception`) may have
            # acquired something already, and the plugin is not registered, so it will
            # not go through unload later. A setup that raises an `Exception` is not
            # rolled back, as before.
            await self._roll_back(loaded, "setup was interrupted")
            raise

        return loaded

    async def _roll_back(self, loaded: BasePlugin, reason: str) -> None:
        # Called from an `except` block that re-raises the original exception, so this
        # never raises, not even a `BaseException` such as the cancellation of the
        # teardown itself: that would replace the exception that is being propagated.
        try:
            await run_with_time_limit(
                coroutine=loaded.on_teardown(),
                timeout=self._extension_timeouts.teardown,
            )
        except BaseException as teardown_exc:
            default_logger.opt(exception=teardown_exc).error(
                "Failed to tear down plugin {} after {}.", loaded, reason
            )

    async def on_unregister(
        self,
        loaded: BasePlugin,
        context: dict,
    ) -> BasePlugin:
        # Nothing can start it from here on, not even a start that already waits for its
        # last run to end: it would run while it is torn down, or after it was unloaded.
        loaded._is_unloaded = True
        try:
            return await self._stop_and_tear_down(loaded=loaded, context=context)
        except BaseException:
            # Refused or cancelled: it stays loaded.
            loaded._is_unloaded = False
            raise

    async def _stop_and_tear_down(
        self, loaded: BasePlugin, context: dict
    ) -> BasePlugin:
        timeout = context["timeout"]
        force_unload = context["force_unload"]
        logger = context["logger"]

        # No CancelledError handler here: `asyncio.wait_for` times this out by cancelling
        # it, and only turns that into TimeoutError if the cancellation propagates.
        # Swallowing it made a stop that never finished look successful, so the plugin
        # was unloaded without `force_unload`.
        async def _stop_plugin() -> None:
            if loaded.status.state == State.RUNNING:
                await loaded.stop()
            # A plugin that is stopped, now or before the unload, can still be finishing
            # its run, and must not be torn down under it.
            await loaded.wait_until_stopped()

        # `force_unload` means the plugin leaves the registry whatever happens, so the
        # forced cancellation must never be able to abort the unload it is meant to
        # guarantee, nor hold it up: a run that ignores its cancellation is given up on
        # after `timeout`.
        #
        # `cancel()` only accepts a RUNNING plugin. A signalled refusal and a stop that
        # timed out inside `on_stopped` (the timeout cancels it, so it is never
        # committed) roll back to RUNNING. A stop that was committed, or that raised an
        # unhandled exception and left the plugin FATAL, can leave its run going on.
        #
        # A cancellation can fail on its own terms, since a plugin's `on_cancelled` hook
        # can raise and take the plugin fatal. That is logged and swallowed for the same
        # reason: the unload still has to finish.
        async def _force_cancel_plugin() -> None:
            try:
                async with asyncio.timeout(timeout):
                    if loaded.status.state is State.RUNNING:
                        await loaded.cancel()
                    else:
                        await loaded._cancel_run_still_draining()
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
            await run_with_time_limit(
                coroutine=loaded.on_teardown(),
                timeout=self._extension_timeouts.teardown,
            )
        except (
            plugins_signal_excs.PluginTeardownError,
            TaskInterruptedError,
        ) as exc:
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

    async def on_shutdown(self, loaded: BasePlugin, context: dict) -> None:
        logger = context.get("logger", default_logger)
        try:
            await run_with_time_limit(
                coroutine=loaded.on_teardown(),
                timeout=self._extension_timeouts.teardown,
            )
        except Exception as exc:
            logger.error(
                "  - Failed to tear down plugin {} due to error: {}",
                loaded,
                exc,
            )
