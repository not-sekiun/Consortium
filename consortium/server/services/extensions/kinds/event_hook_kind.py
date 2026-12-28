import uuid
from collections.abc import Sequence

from loguru import logger as default_logger

from consortium.api.models.enums import EventType
from consortium.framework.event_hooks.base_event_hook import BaseEventHook
from consortium.framework.framework_exceptions.event_hooks_framework_exceptions import (
    EventHooksFrameworkError,
)
from consortium.framework.framework_exceptions.extensions_framework_exceptions import (
    ExtensionConfigurationError,
)
from consortium.framework.service_exceptions.event_hooks_service_exceptions import (
    EventHookNotFoundError,
    EventHookSetupError,
    EventHookTeardownError,
)
from consortium.framework.service_exceptions.events_service_exceptions import (
    EventHandlerAlreadyRegisteredError,
)
from consortium.framework.signal_exceptions import (
    event_hooks_signal_exceptions as event_hook_framework_excs,
)
from consortium.server.models.server_models import ExtensionTimeoutsConfigModel
from consortium.server.services.events_service import EventsService
from consortium.server.services.extensions.kinds.extension_kind import (
    ExtensionKind,
)
from consortium.server.utils.background_task_utils import (
    TaskInterruptedError,
    run_with_time_limit,
)


class EventHookKind(ExtensionKind[BaseEventHook]):
    manifest_type = "event-hook"
    entry_point_type = BaseEventHook
    # `ExtensionConfigurationError` is every kind's metadata error (a bad label, version,
    # ...), which no kind-specific base covers.
    framework_error = (EventHooksFrameworkError, ExtensionConfigurationError)
    # What the registry raises when no extension of this kind has the ID asked for.
    not_found = EventHookNotFoundError

    def __init__(
        self,
        events_service: EventsService,
        extension_timeouts: ExtensionTimeoutsConfigModel,
    ) -> None:
        self._events_service = events_service
        self._extension_timeouts = extension_timeouts

    def get_id(self, loaded: BaseEventHook) -> uuid.UUID:
        return loaded.event_hook_id

    async def on_register(
        self,
        loaded: BaseEventHook,
        context: dict,
        registered: Sequence[BaseEventHook],
    ) -> BaseEventHook:
        # Declared types are registered before `on_setup` runs, not after. The events
        # service is the single source of truth for a hook's subscriptions and
        # `subscribe_to_event_type`/`unsubscribe_from_event_type` reach it unconditionally,
        # so a hook that resolves further subscriptions at runtime (from a configuration
        # file, for example) needs the declared set already registered by the time
        # `on_setup` runs: otherwise a subscribe call from `on_setup` would race the bulk
        # registration below (double-registering the same type), and an unsubscribe call
        # for a declared type would find nothing registered yet and silently no-op.
        # Registering first means a failed `on_setup` can leave the declared handlers
        # behind, so both except blocks below roll the registration back explicitly.
        for event_type in type(loaded).event_types:
            self._events_service.register_event_handler_to_event_type(
                event_type=event_type,
                event_handler=loaded._handle_event,
            )

        try:
            await run_with_time_limit(
                coroutine=loaded.on_setup(), timeout=self._extension_timeouts.setup
            )
        except (
            event_hook_framework_excs.EventHookSetupError,
            TaskInterruptedError,
        ) as exc:
            self._deregister_all_event_types(loaded)
            raise EventHookSetupError(
                event_hook_str=str(loaded),
                error_message=exc.message,
                detail=exc.detail,
            ) from None
        except Exception as exc:
            self._deregister_all_event_types(loaded)
            raise EventHookSetupError(
                event_hook_str=str(loaded),
                error_message=(
                    f"An unhandled exception was raised while setting up. "
                    f"{type(exc).__name__}: {exc}"
                ),
                detail={"type": type(exc).__name__, "message": str(exc)},
            ) from exc
        except BaseException:
            # A cancelled setup (or anything else that is not an `Exception`) leaves the
            # hook out of the registry with its subscriptions behind: it would keep
            # receiving events, and loading it again would subscribe it twice.
            self._deregister_all_event_types(loaded)
            raise

        loaded._is_set_up = True
        return loaded

    async def on_unregister(
        self,
        loaded: BaseEventHook,
        context: dict,
    ) -> BaseEventHook:
        timeout = context["timeout"]
        force_unload = context.get("force_unload", False)
        logger = context.get("logger", default_logger)
        # Unsubscribed, and the handlers already running waited for, before it tears
        # down: no event reaches a hook that is tearing down or torn down. If the unload
        # is refused or cancelled, the subscriptions are restored, so the hook is left
        # loaded and receiving events as it was.
        # Filled in as the subscriptions are removed, so a cancelled wait still leaves
        # what to restore. Starts with what is subscribed now.
        removed = self._events_service.get_event_types_from_registered_event_handler(
            event_handler=loaded._handle_event,
        )
        try:
            (
                _,
                drained,
            ) = await self._events_service.deregister_event_handler_from_all_event_types_and_wait(
                event_handler=loaded._handle_event,
                timeout=timeout,
                deregistered=removed,
            )
            if not drained:
                if not force_unload:
                    raise EventHookTeardownError(
                        event_hook_str=str(loaded),
                        error_message=(
                            f"Its event handler was still running after {timeout} "
                            f"seconds."
                        ),
                    )
                logger.warning(
                    "Event hook {} was still handling an event after {} seconds: "
                    "cancelling its handler, and unloading it.",
                    loaded,
                    timeout,
                )
                await self._cancel_handler(
                    loaded=loaded, timeout=timeout, logger=logger, deregistered=removed
                )
            try:
                await run_with_time_limit(
                    coroutine=loaded.on_teardown(),
                    timeout=self._extension_timeouts.teardown,
                )
            except (
                event_hook_framework_excs.EventHookTeardownError,
                TaskInterruptedError,
            ) as exc:
                if not force_unload:
                    raise EventHookTeardownError(
                        event_hook_str=str(loaded),
                        error_message=exc.message,
                        detail=exc.detail,
                    ) from None
                logger.opt(exception=exc).error(
                    "Failed to tear down event hook {} while forcing its unload. "
                    "Unloading it regardless.",
                    loaded,
                )
            except Exception as exc:
                if not force_unload:
                    raise EventHookTeardownError(
                        event_hook_str=str(loaded),
                        error_message=(
                            f"An unhandled exception was raised while tearing down. "
                            f"{type(exc).__name__}: {exc}"
                        ),
                        detail={"type": type(exc).__name__, "message": str(exc)},
                    ) from None
                logger.opt(exception=exc).error(
                    "Failed to tear down event hook {} while forcing its unload. "
                    "Unloading it regardless.",
                    loaded,
                )
        except BaseException:
            self._restore_event_types(loaded=loaded, event_types=removed)
            raise
        # `on_teardown`, or a handler that ignored cancellation and kept running during
        # it, can have subscribed the hook again. Drop anything added while tearing
        # down so an unloaded hook never stays registered.
        self._deregister_all_event_types(loaded)
        # The same instance can be loaded, and set up, again.
        loaded._is_set_up = False
        return loaded

    async def on_shutdown(self, loaded: BaseEventHook, context: dict) -> None:
        logger = context.get("logger", default_logger)
        timeout = context["timeout"]
        # As for `on_unregister`, but shutdown has to finish: a handler still running
        # after `timeout` is cancelled and waited for, up to `timeout` more, and the hook
        # is torn down even if it ignores the cancellation.
        try:
            (
                _,
                drained,
            ) = await self._events_service.deregister_event_handler_from_all_event_types_and_wait(
                event_handler=loaded._handle_event,
                timeout=timeout,
            )
            if not drained:
                logger.warning(
                    "  - Event hook {} was still handling an event after {} seconds: "
                    "cancelling its handler, and tearing it down.",
                    loaded,
                    timeout,
                )
                await self._cancel_handler(
                    loaded=loaded, timeout=timeout, logger=logger
                )
        except Exception as exc:
            logger.error(
                "  - Failed to unsubscribe event hook {} due to error: {}",
                loaded,
                exc,
            )
        try:
            await run_with_time_limit(
                coroutine=loaded.on_teardown(),
                timeout=self._extension_timeouts.teardown,
            )
        except Exception as exc:
            logger.error(
                "  - Failed to tear down event hook {} due to error: {}",
                loaded,
                exc,
            )
        finally:
            try:
                self._deregister_all_event_types(loaded)
            except Exception as exc:
                logger.error(
                    "  - Failed to unsubscribe event hook {} due to error: {}",
                    loaded,
                    exc,
                )

    # What a forced unload and shutdown escalate to once the handler has outlasted the
    # wait for it, as a forced plugin unload cancels the plugin: the hook is not torn
    # down under a handler that is still running, unless it ignores the cancellation.
    async def _cancel_handler(
        self,
        loaded: BaseEventHook,
        timeout: float | None,
        logger,
        deregistered: list[EventType] | None = None,
    ) -> None:
        if not await self._events_service._cancel_in_flight_invocations(
            event_handler=loaded._handle_event,
            timeout=timeout,
            deregistered=deregistered,
        ):
            logger.warning(
                "  - Event hook {} ignored the cancellation of its handler for {} "
                "seconds and is torn down while it still runs.",
                loaded,
                timeout,
            )

    # Synchronous on purpose: it runs on setup rollback (including `except BaseException`
    # of a cancelled setup) and after `on_teardown`, where awaiting is not possible or
    # not needed.
    def _deregister_all_event_types(self, loaded: BaseEventHook) -> None:
        self._events_service.deregister_event_handler_from_all_event_types(
            event_handler=loaded._handle_event,
        )

    def _restore_event_types(
        self, loaded: BaseEventHook, event_types: Sequence[EventType]
    ) -> None:
        for event_type in event_types:
            try:
                self._events_service.register_event_handler_to_event_type(
                    event_type=event_type,
                    event_handler=loaded._handle_event,
                )
            except EventHandlerAlreadyRegisteredError:
                # Subscribed again meanwhile (by its own teardown, for example).
                pass
