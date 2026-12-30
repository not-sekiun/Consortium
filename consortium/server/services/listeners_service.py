import copy
import functools
import uuid
from collections.abc import Callable, Collection
from typing import Any

from loguru import logger

from consortium.api.models.enums import EventType, State
from consortium.api.models.listener_models import ListenerSort
from consortium.framework._core.logger_type import LoggerType
from consortium.framework._core.runnables import RunnableLifeCycle
from consortium.framework._core.runnables.runnable_status import RunnableStatusError
from consortium.framework.framework_exceptions.listeners_framework_exceptions import (
    ListenerAlreadyRunningError,
)
from consortium.framework.framework_exceptions.options_framework_exceptions import (
    OptionValueValidationError,
)
from consortium.framework.listeners.base_listener import BaseListener
from consortium.framework.service_exceptions.listeners_service_exceptions import (
    InvalidListenerParameterNameError,
    InvalidListenerParameterValueError,
    ListenerNotFoundError,
)
from consortium.framework.services.listeners_service import (
    ListenersServiceProtocol,
)
from consortium.server.models.server_models import ExtensionTimeoutsConfigModel
from consortium.server.services.events_service import EventsService
from consortium.server.services.listener_templates_service import (
    ListenerTemplatesService,
)
from consortium.server.utils.background_task_utils import run_async_background_task
from consortium.server.utils.collection_utils import filter_sort_and_page_items
from consortium.server.utils.error_utils import (
    log_and_propagate_error_on_service_method,
)
from consortium.server.utils.runnable_utils import (
    cancel_within_time_limit,
    start_within_time_limit,
    stop_within_time_limit,
)
from consortium.server.utils.uuid_utils import normalize_uuid


class ListenersService(ListenersServiceProtocol):
    def __init__(
        self,
        listener_templates_service: ListenerTemplatesService,
        events_service: EventsService,
        extension_timeouts: ExtensionTimeoutsConfigModel,
    ):
        self._listener_templates_service = listener_templates_service
        self._events_service = events_service
        self._extension_timeouts = extension_timeouts
        self._listeners = {}
        self._run_ended_callbacks: dict[
            str, Callable[[State, RunnableStatusError | None], None]
        ] = {}
        self._logger = logger.bind(
            logger_name=str(self), logger_type=LoggerType.SERVICE_LOGGER
        )
        self._logger.debug("Started {}", self)

    def __str__(self) -> str:
        return "Listeners Service"

    def __repr__(self) -> str:
        return (
            f"ListenersService("
            f"listener_templates_service={self._listener_templates_service!r}"
            f")"
        )

    def _handle_run_ended(
        self,
        listener: BaseListener,
        state: State,
        error: RunnableStatusError | None,
    ) -> None:
        if state is State.COMPLETED:
            event_type = EventType.LISTENER_COMPLETED
            message = f"Completed listener: {listener}"
            self._logger.info("{}", message)
        else:
            event_type = (
                EventType.LISTENER_RUNTIME_ERRORED
                if state is State.ERRORED
                else EventType.LISTENER_FATAL
            )
            message = str(error)
            self._logger.error("{}", message)
        self._logger.debug("- {!r}", listener)
        run_async_background_task(
            coroutine=self._events_service.trigger(
                event_type=event_type,
                message=message,
                data=listener.to_json(),
            )
        )

    def _attach_run_ended_handler(self, listener: BaseListener) -> None:
        if not isinstance(listener, RunnableLifeCycle):
            return
        callback = functools.partial(self._handle_run_ended, listener)
        self._run_ended_callbacks[str(listener.listener_id)] = callback
        listener._add_on_run_ended_callback(callback)

    def _detach_run_ended_handler(self, listener: BaseListener) -> None:
        callback = self._run_ended_callbacks.pop(str(listener.listener_id), None)
        if callback is not None and isinstance(listener, RunnableLifeCycle):
            listener._remove_on_run_ended_callback(callback)

    @log_and_propagate_error_on_service_method
    def get(self, listener_id: str | uuid.UUID) -> BaseListener:
        listener_id = normalize_uuid(listener_id)

        try:
            listener = self._listeners[listener_id]
        except KeyError:
            raise ListenerNotFoundError(listener_id=listener_id) from None
        self._logger.debug("Retrieved listener: {!r}", listener)
        return listener

    @log_and_propagate_error_on_service_method
    def get_all(
        self,
        listener_type: str | None = None,
        status: State | None = None,
        ids: Collection[str | uuid.UUID] | None = None,
        id_prefix: str | None = None,
        search: str | None = None,
        sort: ListenerSort = "datetime_created",
        limit: int | None = None,
        offset: int | None = None,
    ) -> list[BaseListener]:
        listeners = list(self._listeners.values())
        if listener_type is not None:
            listeners = [
                listener
                for listener in listeners
                if listener.listener_type == listener_type
            ]
        if status is not None:
            listeners = [
                listener for listener in listeners if listener.status.state == status
            ]
        listeners = filter_sort_and_page_items(
            items=listeners,
            get_id=lambda listener: listener.listener_id,
            get_search_texts=lambda listener: (listener.name, listener.description),
            sort_keys={
                "datetime_created": lambda listener: listener.datetime_created,
                "name": lambda listener: listener.name,
            },
            ids=ids,
            id_prefix=id_prefix,
            search=search,
            sort=sort,
            limit=limit,
            offset=offset,
        )
        self._logger.debug("Retrieved listeners ({} retrieved)", len(listeners))
        return listeners

    @log_and_propagate_error_on_service_method
    def create(
        self,
        listener_template_id: str | uuid.UUID,
        parameters: dict[str, Any],
        name: str | None = None,
        description: str = "",
    ) -> BaseListener:
        listener_template = self._listener_templates_service.get(
            listener_template_id=listener_template_id,
        )

        listener = listener_template.create_listener(
            name=name,
            description=description,
            parameters=parameters,
        )
        self._listeners[str(listener.listener_id)] = listener
        self._attach_run_ended_handler(listener)
        run_async_background_task(
            coroutine=self._events_service.trigger(
                event_type=EventType.LISTENER_CREATED,
                message=f"Created listener: {listener}",
                data=listener.to_json(),
            )
        )
        self._logger.info("Created listener: {}", listener)
        self._logger.debug("- {!r}", listener)

        return listener

    @log_and_propagate_error_on_service_method
    def delete(self, listener_id: str | uuid.UUID) -> None:
        listener = self.get(listener_id=listener_id)
        if listener._is_in_use():
            raise ListenerAlreadyRunningError(
                runnable_str=str(listener),
            )

        deleted_listener = self._listeners.pop(str(listener.listener_id))
        self._detach_run_ended_handler(deleted_listener)
        run_async_background_task(
            coroutine=self._events_service.trigger(
                event_type=EventType.LISTENER_DELETED,
                message=f"Deleted listener: {deleted_listener}",
                data=deleted_listener.to_json(),
            )
        )
        self._logger.info("Deleted listener: {}", deleted_listener)
        self._logger.debug("- {!r}", deleted_listener)

    @log_and_propagate_error_on_service_method
    def update(
        self,
        listener_id: str | uuid.UUID,
        name: str | None = None,
        description: str | None = None,
        parameters: dict[str, Any] | None = None,
    ) -> BaseListener:
        listener = self.get(listener_id=listener_id)

        # Changed dictionary is used to track what attributes were updated. This data
        # is sent as part of the `LISTENER_UPDATED` event.
        updated = {}
        # Update parameters first before updating name and description so that if
        # parameter validation raises an error it prevents any other updates from being
        # applied, maintaining atomicity. A parameter update never touches the name: the
        # name is display metadata set explicitly (or generated at creation), whereas the
        # endpoint is always derived from the parameters and so is recomputed below.
        if parameters is not None:
            # Cannot update running listeners because the parameters change wont be
            # reflected in the listener.
            if listener._is_in_use():
                raise ListenerAlreadyRunningError(
                    runnable_str=str(listener),
                )

            # Fill in any missing parameters with values from the existing set of
            # parameters. Resolved into a local dict: back-filling into the argument
            # would silently expand the caller's partial update into the full set.
            # `parameter_value` could be a list or a dict, so deep copy to prevent
            # reference sharing.
            resolved_parameters = dict(parameters)
            for parameter_name, parameter_value in listener.parameters.items():
                if (
                    parameter_name not in resolved_parameters
                    and parameter_name in listener.creating_listener_template.options
                ):
                    resolved_parameters[parameter_name] = copy.deepcopy(parameter_value)

            # Perform validation of the resolved parameters if they are being updated.
            for parameter_name, parameter_value in resolved_parameters.items():
                if parameter_name not in listener.creating_listener_template.options:
                    raise InvalidListenerParameterNameError(
                        listener_str=str(listener),
                        parameter_name=parameter_name,
                    )
                option = listener.creating_listener_template.options[parameter_name]
                # Allow `None` only for optional options without a concrete default, as
                # creation does.
                if (
                    parameter_value is None
                    and not option.required
                    and option.default_value is None
                ):
                    continue
                try:
                    option.validate_value(value=parameter_value)
                except OptionValueValidationError as exc:
                    raise InvalidListenerParameterValueError(
                        listener_str=str(listener),
                        parameter_name=parameter_name,
                        parameter_value=str(parameter_value),
                        error_message=str(exc),
                        detail=exc.detail,
                    ) from None

            if resolved_parameters == listener.parameters:
                # No parameter changes so skip updating.
                pass
            else:
                # Create a temporary listener whose attributes we copy over to the
                # existing listener. This allows us to perform the `endpoint`
                # resolution required to update the attribute without inadvertently
                # overwriting any existing state within the existing listener. The
                # temporary listener's generated name is deliberately discarded: names
                # are not derived from parameters, so an update must leave the existing
                # listener's name alone.
                temp_listener = listener.creating_listener_template.create_listener(
                    parameters=resolved_parameters,
                )
                listener.endpoint = temp_listener.endpoint
                old_parameters = copy.deepcopy(listener.parameters)
                listener.parameters = copy.deepcopy(temp_listener.parameters)
                updated["parameters"] = {
                    "old": old_parameters,  # `old_parameters` is already a deep copy
                    "new": copy.deepcopy(listener.parameters),
                }
                self._logger.info("Updated parameters for listener {}", listener)
                for parameter_name in old_parameters:
                    if parameter_name not in listener.parameters:
                        self._logger.info(
                            "- Removed parameter '{}', which the template no longer has",
                            parameter_name,
                        )
                for parameter_name, parameter_value in listener.parameters.items():
                    # Not there if the template got the option after the listener
                    # was created, which a remote one can.
                    old_value = old_parameters.get(parameter_name)
                    if parameter_value != old_value:
                        self._logger.info(
                            "- Updated parameter '{}' from {!r} to {!r}",
                            parameter_name,
                            old_value,
                            parameter_value,
                        )
                self._logger.debug("- {!r}", listener)

        if name is not None and name != listener.name:
            old_name = listener.name
            listener.name = name
            self._logger.info(
                "Updated name for listener {} from '{}' to '{}'",
                listener,
                old_name,
                listener.name,
            )
            self._logger.debug("- {!r}", listener)
            updated["name"] = {
                "old": old_name,
                "new": listener.name,
            }

        if description is not None and description != listener.description:
            old_description = listener.description
            listener.description = description
            self._logger.info(
                "Updated description for listener {} from '{}' to '{}'",
                listener,
                old_description,
                listener.description,
            )
            self._logger.debug(
                "- {!r}",
                listener,
            )
            updated["description"] = {
                "old": old_description,
                "new": description,
            }

        # Only fire events for meaningful changes, skip firing if a no-op update
        # occurred.
        if updated:
            run_async_background_task(
                coroutine=self._events_service.trigger(
                    event_type=EventType.LISTENER_UPDATED,
                    message=f"Updated listener: {listener}",
                    data={
                        "listener": listener.to_json(),
                        "updated": updated,
                    },
                )
            )
        else:
            self._logger.debug(
                "No updates applied to listener {} as no changes were detected even "
                "though the update method was called",
                listener,
            )

        return listener

    @log_and_propagate_error_on_service_method
    async def start(
        self, listener_id: str | uuid.UUID, blocking: bool = False
    ) -> BaseListener:
        listener = self.get(listener_id=listener_id)

        await start_within_time_limit(
            runnable=listener, blocking=blocking, timeout=self._extension_timeouts.start
        )

        run_async_background_task(
            coroutine=self._events_service.trigger(
                event_type=EventType.LISTENER_STARTED,
                message=f"Started listener: {listener}",
                data=listener.to_json(),
            )
        )
        self._logger.info("Started listener: {}", listener)
        self._logger.debug("- {!r}", listener)

        return listener

    @log_and_propagate_error_on_service_method
    async def stop(
        self, listener_id: str | uuid.UUID, blocking: bool = False
    ) -> BaseListener:
        listener = self.get(listener_id=listener_id)

        await stop_within_time_limit(
            runnable=listener, blocking=blocking, timeout=self._extension_timeouts.stop
        )

        run_async_background_task(
            coroutine=self._events_service.trigger(
                event_type=EventType.LISTENER_STOPPED,
                message=f"Stopped listener: {listener}",
                data=listener.to_json(),
            )
        )
        self._logger.info("Stopped listener: {}", listener)
        self._logger.debug("- {!r}", listener)

        return listener

    @log_and_propagate_error_on_service_method
    async def cancel(
        self, listener_id: str | uuid.UUID, blocking: bool = False
    ) -> BaseListener:
        listener = self.get(listener_id=listener_id)

        await cancel_within_time_limit(
            runnable=listener,
            blocking=blocking,
            timeout=self._extension_timeouts.cancel,
        )

        run_async_background_task(
            coroutine=self._events_service.trigger(
                event_type=EventType.LISTENER_CANCELLED,
                message=f"Cancelled listener: {listener}",
                data=listener.to_json(),
            )
        )
        self._logger.info("Cancelled listener: {}", listener)
        self._logger.debug("- {!r}", listener)

        return listener
