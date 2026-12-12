import uuid
from collections.abc import Sequence

from loguru import logger as default_logger

from consortium.framework._core.framework_exceptions.event_hooks_framework_exceptions import (
    EventHooksFrameworkError,
)
from consortium.framework.event_hooks.base_event_hook import BaseEventHook
from consortium.framework.signal_exceptions import (
    event_hooks_signal_exceptions as event_hook_framework_excs,
)
from consortium.server.exceptions.service_exceptions.event_hooks_service_exceptions import (
    ConflictingEventHookLabelError,
    DuplicateEventHookLabelError,
    EventHookAlreadyRegisteredError,
    EventHookDependencyCycleError,
    EventHookDependsOnInvalidExtensionDependencyError,
    EventHookEntryPointModuleNotFoundError,
    EventHookInterfaceError,
    EventHookManifestFileNotFoundError,
    EventHookNotFoundError,
    EventHookSetupError,
    EventHookSymbolNotFoundError,
    EventHookTeardownError,
    ExtensionDependencyNotFoundError,
    IncompatibleEventHookFrameworkVersionError,
    IncompatibleExtensionDependencyVersionError,
    IncompatibleThirdPartyDependencyVersionError,
    InternalEventHookError,
    InvalidEventHookManifestFileJSONError,
    InvalidEventHookManifestFileSchemaError,
    InvalidEventHookPyProjectFileDependencyError,
    InvalidEventHookPyProjectFileTOMLError,
    ThirdPartyDependencyNotFoundError,
)
from consortium.server.services.events_service import EventsService
from consortium.server.services.extension_kinds.extension_kind import (
    ExtensionKind,
    ExtensionLoadingExceptions,
)


class EventHookKind(ExtensionKind[BaseEventHook, BaseEventHook]):
    manifest_type = "event-hook"
    entry_point_type = BaseEventHook
    framework_error = EventHooksFrameworkError
    # Raise event hook exceptions directly from the shared loader/registry pipeline instead
    # of raising generic extension exceptions and remapping them downstream.
    exceptions = ExtensionLoadingExceptions(
        manifest_file_not_found=EventHookManifestFileNotFoundError,
        invalid_manifest_file_json=InvalidEventHookManifestFileJSONError,
        invalid_manifest_file_schema=InvalidEventHookManifestFileSchemaError,
        invalid_pyproject_file_toml=InvalidEventHookPyProjectFileTOMLError,
        invalid_pyproject_file_dependency=InvalidEventHookPyProjectFileDependencyError,
        third_party_dependency_not_found=ThirdPartyDependencyNotFoundError,
        incompatible_third_party_dependency_version=IncompatibleThirdPartyDependencyVersionError,
        entry_point_module_not_found=EventHookEntryPointModuleNotFoundError,
        symbol_not_found=EventHookSymbolNotFoundError,
        interface_error=EventHookInterfaceError,
        internal_error=InternalEventHookError,
        incompatible_framework_version=IncompatibleEventHookFrameworkVersionError,
        extension_dependency_not_found=ExtensionDependencyNotFoundError,
        incompatible_extension_dependency_version=IncompatibleExtensionDependencyVersionError,
        depends_on_invalid_extension_dependency=EventHookDependsOnInvalidExtensionDependencyError,
        dependency_cycle=EventHookDependencyCycleError,
        conflicting_label=ConflictingEventHookLabelError,
        not_found=EventHookNotFoundError,
        already_registered=EventHookAlreadyRegisteredError,
        duplicate_label=DuplicateEventHookLabelError,
    )

    def __init__(self, events_service: EventsService) -> None:
        self._events_service = events_service

    def get_id(self, loaded: BaseEventHook) -> uuid.UUID:
        return loaded.event_hook_id

    def assemble(self, entry: BaseEventHook) -> BaseEventHook:
        return entry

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
                event_handler=loaded.on_triggered,
            )

        try:
            await loaded.on_setup()
        except event_hook_framework_excs.EventHookSetupError as exc:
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

        return loaded

    async def on_unregister(
        self,
        loaded: BaseEventHook,
        context: dict,
    ) -> BaseEventHook:
        try:
            await loaded.on_teardown()
        except event_hook_framework_excs.EventHookTeardownError as exc:
            raise EventHookTeardownError(
                event_hook_str=str(loaded),
                error_message=exc.message,
                detail=exc.detail,
            ) from None
        except Exception as exc:
            raise EventHookTeardownError(
                event_hook_str=str(loaded),
                error_message=(
                    f"An unhandled exception was raised while tearing down. "
                    f"{type(exc).__name__}: {exc}"
                ),
                detail={"type": type(exc).__name__, "message": str(exc)},
            ) from None
        self._deregister_all_event_types(loaded)
        return loaded

    async def on_shutdown_prepare(self, loaded: BaseEventHook, context: dict) -> None:
        logger = context.get("logger", default_logger)
        # Run for every event hook before any of them tears down, so no event reaches a
        # hook that is tearing down or already torn down, including one that an earlier
        # hook's teardown emitted and that is still queued.
        try:
            self._deregister_all_event_types(loaded)
        except Exception as exc:
            logger.error(
                "  - Failed to unsubscribe event hook {} due to error: {}",
                loaded,
                exc,
            )

    async def on_shutdown(self, loaded: BaseEventHook, context: dict) -> None:
        logger = context.get("logger", default_logger)
        try:
            await loaded.on_teardown()
        except Exception as exc:
            logger.error(
                "  - Failed to tear down event hook {} due to error: {}",
                loaded,
                exc,
            )

    # Deregistration is driven by what is actually registered with the events service,
    # rather than by the hook's declared or (formerly) locally-tracked subscriptions,
    # which may have changed after (or during) loading. Using the declared set would try
    # to remove subscriptions that were never registered and leave behind ones added at
    # runtime. Shared by the `on_register` except blocks (rolling back a failed or
    # cancelled setup), `on_unregister` and `on_shutdown_prepare`.
    def _deregister_all_event_types(self, loaded: BaseEventHook) -> None:
        registered_event_types = (
            self._events_service.get_event_types_from_registered_event_handler(
                event_handler=loaded.on_triggered,
            )
        )
        for event_type in registered_event_types:
            self._events_service.deregister_event_handler_from_event_type(
                event_type=event_type,
                event_handler=loaded.on_triggered,
            )
