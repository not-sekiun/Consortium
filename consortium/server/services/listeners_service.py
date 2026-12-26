import copy
import functools
import uuid
from collections.abc import Callable
from typing import Any

from loguru import logger

from consortium.api.models.enums import EventType, State
from consortium.framework._core.runnables import RunnableLifeCycle
from consortium.framework._core.runnables.runnable_status import RunnableStatusError
from consortium.framework.framework_exceptions.listeners_framework_exceptions import (
    ListenerAlreadyRunningError,
)
from consortium.framework.framework_exceptions.options_framework_exceptions import (
    OptionValueValidationError,
)
from consortium.framework.listeners.base_listener import BaseListener
from consortium.server.exceptions.service_exceptions.listeners_service_exceptions import (
    InvalidListenerParameterNameError,
    InvalidListenerParameterValueError,
    ListenerAlreadyExistsError,
    ListenerNotFoundError,
)
from consortium.server.models.logging_models import LoggerType
from consortium.server.services.events_service import EventsService
from consortium.server.services.listener_templates_service import (
    ListenerTemplatesService,
)
from consortium.server.utils.background_task_utils import run_async_background_task
from consortium.server.utils.error_utils import (
    log_and_propagate_error_on_service_method,
)
from consortium.server.utils.uuid_utils import normalize_uuid


class ListenersService:
    def __init__(
        self,
        listener_templates_service: ListenerTemplatesService,
        events_service: EventsService,
    ):
        self._listener_templates_service = listener_templates_service
        self._events_service = events_service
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

    def _handle_listener_run_ended(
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
            coroutine=self._events_service.trigger_event(
                event_type=event_type,
                message=message,
                data=listener.to_json(),
            )
        )

    def _attach_run_ended_handler(self, listener: BaseListener) -> None:
        if not isinstance(listener, RunnableLifeCycle):
            return
        callback = functools.partial(self._handle_listener_run_ended, listener)
        self._run_ended_callbacks[str(listener.listener_id)] = callback
        listener._add_on_run_ended_callback(callback)

    def _detach_run_ended_handler(self, listener: BaseListener) -> None:
        callback = self._run_ended_callbacks.pop(str(listener.listener_id), None)
        if callback is not None and isinstance(listener, RunnableLifeCycle):
            listener._remove_on_run_ended_callback(callback)

    @log_and_propagate_error_on_service_method
    def get_listener_by_listener_id(self, listener_id: str | uuid.UUID) -> BaseListener:
        """Returns a registered listener by its ID.

        Args:
            listener_id: The ID of the listener to retrieve.

        Returns:
            The requested listener.

        Raises:
            ListenerNotFoundError: If no listener with the given ID exists.
        """
        listener_id = normalize_uuid(listener_id)

        try:
            listener = self._listeners[listener_id]
        except KeyError:
            raise ListenerNotFoundError(listener_id=listener_id) from None
        self._logger.debug("Retrieved listener: {!r}", listener)
        return listener

    @log_and_propagate_error_on_service_method
    def get_all_listeners(self) -> list[BaseListener]:
        """Returns all registered listeners.

        Returns:
            A list of all registered listeners. Empty if none exist.
        """
        all_listeners = list(self._listeners.values())
        self._logger.debug(
            "Retrieved all listeners ({} retrieved)",
            len(all_listeners),
        )
        return all_listeners

    @log_and_propagate_error_on_service_method
    def create_listener_from_listener_template_by_listener_template_id(
        self,
        listener_template_id: str | uuid.UUID,
        parameters: dict[str, Any],
        name: str | None = None,
        description: str = "",
    ) -> BaseListener:
        """Creates and registers a listener from the specified listener template.

        Emits a `LISTENER_CREATED` event.

        Args:
            listener_template_id: The ID of the listener template to use.
            parameters: The parameters to pass to the listener
                template when creating the listener.
            name: An optional display name for the new listener. If
                omitted, a random human-readable name is generated.
            description: An optional description for the new listener.

        Returns:
            The newly created and registered listener instance.

        Raises:
            ListenerTemplateIDNotFoundError: If no listener template with the given ID
                exists.
            MissingRequiredListenerTemplateOptionError: If a required template option is
                absent from parameters.
            ListenerTemplateOptionNotFoundError: If parameters contains an option name
                the template does not declare.
            ListenerTemplateOptionValueValidationError: If a parameter value fails type
                or constraint validation.
            ListenerTemplateValidatingFunctionError: If the template's validating
                function rejects the resolved option set.

        Note that every option validation error above is raised by the template before
        the listener is instantiated, so nothing is registered and no
        `LISTENER_CREATED` event is emitted when one occurs.
        """
        listener_template = self._listener_templates_service.get_listener_template_by_listener_template_id(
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
            coroutine=self._events_service.trigger_event(
                event_type=EventType.LISTENER_CREATED,
                message=f"Created listener: {listener}",
                data=listener.to_json(),
            )
        )
        self._logger.info("Created listener: {}", listener)
        self._logger.debug("- {!r}", listener)

        return listener

    @log_and_propagate_error_on_service_method
    def add_listener(self, listener: BaseListener) -> None:
        """Adds an already-instantiated listener to the service.

        Unlike `create_listener_from_listener_template_by_listener_template_id`, this
        method accepts a pre-built listener instance. Emits a `LISTENER_ADDED` event.

        Args:
            listener: The listener instance to add.

        Raises:
            ListenerAlreadyExistsError: If a listener with the same ID is already
                registered.
        """
        if str(listener.listener_id) in self._listeners:
            raise ListenerAlreadyExistsError(
                listener_id=str(listener.listener_id),
            )

        run_async_background_task(
            coroutine=self._events_service.trigger_event(
                event_type=EventType.LISTENER_ADDED,
                message=f"Added listener: {listener}",
                data=listener.to_json(),
            )
        )
        self._listeners[str(listener.listener_id)] = listener
        self._attach_run_ended_handler(listener)

    @log_and_propagate_error_on_service_method
    def remove_listener_by_listener_id(self, listener_id: str | uuid.UUID) -> None:
        """Removes a registered listener from the service.

        The listener must not be running, starting or stopping, and its last run must have
        ended. Emits a `LISTENER_REMOVED` event.

        Args:
            listener_id: The ID of the listener to remove.

        Raises:
            ListenerNotFoundError: If no listener with the given ID exists.
            ListenerAlreadyRunningError: If the listener is running, starting or
                stopping, or its last run goes on after it was stopped.
        """
        listener = self.get_listener_by_listener_id(listener_id=listener_id)
        if listener._is_in_use():
            raise ListenerAlreadyRunningError(
                runnable_str=str(listener),
            )

        removed_listener = self._listeners.pop(str(listener.listener_id))
        self._detach_run_ended_handler(removed_listener)
        run_async_background_task(
            coroutine=self._events_service.trigger_event(
                event_type=EventType.LISTENER_REMOVED,
                message=f"Removed listener: {removed_listener}",
                data=removed_listener.to_json(),
            )
        )
        self._logger.info("Removed listener: {}", removed_listener)
        self._logger.debug("- {!r}", removed_listener)

    @log_and_propagate_error_on_service_method
    def update_listener_by_listener_id(
        self,
        listener_id: str | uuid.UUID,
        name: str | None = None,
        description: str | None = None,
        parameters: dict[str, Any] | None = None,
    ) -> BaseListener:
        """Updates the name, description, and/or parameters of a registered listener.

        Parameter updates are applied atomically: if validation of any parameter fails,
        no other updates are applied. When `parameters` is provided, missing keys are
        back-filled from the existing parameter set so only the specified fields change.
        Emits a `LISTENER_UPDATED` event when at least one field changes.

        Args:
            listener_id: The ID of the listener to update.
            name: The new display name. When `None`, the name is not
                changed.
            description: The new description. When `None`, the description
                is not changed.
            parameters: A partial or full mapping of parameter
                names to new values. When `None`, parameters are not changed.

        Returns:
            The updated listener instance.

        Raises:
            ListenerNotFoundError: If no listener with the given ID exists.
            ListenerAlreadyRunningError: If a parameter update is attempted while the
                listener is starting, running or stopping, or its last run goes on after
                it was stopped.
            InvalidListenerParameterNameError: If a key in `parameters` is not a valid
                parameter for the creating listener template.
            InvalidListenerParameterValueError: If a value in `parameters` fails
                validation against the creating listener template.
            ListenerTemplateValidatingFunctionError: If the creating listener template's
                validating function rejects the updated set of parameters.
        """
        listener = self.get_listener_by_listener_id(listener_id=listener_id)

        # Changed dictionary is used to track what attributes were updated. This data
        # is sent as part of the `LISTENER_UPDATED` event.
        updated = {}
        # Update parameters first before updating name and description so that if
        # parameter validation raises an error it prevents any other updates from being
        # applied, maintaining atomicity. A parameter update never touches the name: the
        # name is display metadata set explicitly (or generated at creation), whereas the
        # endpoint is always derived from the parameters and so is recomputed below.
        if parameters is not None:
            # Hold a list of fields that are being updated for logging purposes later
            # on. This makes a copy of the parameter keys being updated.
            updated_fields = list(parameters)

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
                for parameter_name in updated_fields:
                    self._logger.info(
                        "- Updated parameter '{}' from {!r} to {!r}",
                        parameter_name,
                        # Not there if the template got the option after the listener
                        # was created, which a remote one can.
                        old_parameters.get(parameter_name),
                        listener.parameters[parameter_name],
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
                coroutine=self._events_service.trigger_event(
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
    async def start_listener_by_listener_id(
        self, listener_id: str | uuid.UUID, blocking: bool = False
    ) -> BaseListener:
        """Starts a registered listener by its ID.

        Emits a `LISTENER_STARTED` event after starting. When its run later ends without
        being stopped or cancelled, a `LISTENER_COMPLETED`, `LISTENER_RUNTIME_ERRORED` or
        `LISTENER_FATAL` event is emitted.

        Args:
            listener_id: The ID of the listener to start.
            blocking: If `True`, waits until the listener has fully started
                before returning. Defaults to `False`.

        Returns:
            The started listener instance.

        Raises:
            ListenerNotFoundError: If no listener with the given ID exists.
            ListenerAlreadyRunningError: If the listener is already in a running state.
            ListenerStartError: If the listener fails to start due to a lifecycle error,
                or does not start within 30 seconds.
            ListenerFatalError: If an unhandled exception escapes the listener's
                `on_started` hook, leaving the listener in a fatal state.
        """
        listener = self.get_listener_by_listener_id(listener_id=listener_id)

        await listener._start_within_time_limit(blocking=blocking)

        run_async_background_task(
            coroutine=self._events_service.trigger_event(
                event_type=EventType.LISTENER_STARTED,
                message=f"Started listener: {listener}",
                data=listener.to_json(),
            )
        )
        self._logger.info("Started listener: {}", listener)
        self._logger.debug("- {!r}", listener)

        return listener

    @log_and_propagate_error_on_service_method
    async def stop_listener_by_listener_id(
        self, listener_id: str | uuid.UUID, blocking: bool = False
    ) -> BaseListener:
        """Stops a registered listener by its ID.

        Emits a `LISTENER_STOPPED` event after stopping.

        Args:
            listener_id: The ID of the listener to stop.
            blocking: If `True`, waits until the listener has fully stopped
                before returning. Defaults to `False`.

        Returns:
            The stopped listener instance.

        Raises:
            ListenerNotFoundError: If no listener with the given ID exists.
            ListenerNotRunningError: If the listener is not currently running.
            ListenerStopError: If the listener fails to stop cleanly, or does not
                stop within 30 seconds.
            ListenerFatalError: If an unhandled exception escapes the listener's
                `on_stopped` hook, leaving the listener in a fatal state.
        """
        listener = self.get_listener_by_listener_id(listener_id=listener_id)

        await listener._stop_within_time_limit(blocking=blocking)

        run_async_background_task(
            coroutine=self._events_service.trigger_event(
                event_type=EventType.LISTENER_STOPPED,
                message=f"Stopped listener: {listener}",
                data=listener.to_json(),
            )
        )
        self._logger.info("Stopped listener: {}", listener)
        self._logger.debug("- {!r}", listener)

        return listener

    @log_and_propagate_error_on_service_method
    async def cancel_listener_by_listener_id(
        self, listener_id: str | uuid.UUID, blocking: bool = False
    ) -> BaseListener:
        """Cancels a registered listener by its ID, forcibly aborting it.

        Unlike stopping, cancellation does not wait for the listener to finish its
        current operation cleanly. Emits a `LISTENER_CANCELLED` event.

        Args:
            listener_id: The ID of the listener to cancel.
            blocking: If `True`, waits until the listener has fully stopped
                before returning. Defaults to `False`.

        Returns:
            The cancelled listener instance.

        Raises:
            ListenerNotFoundError: If no listener with the given ID exists.
            ListenerNotRunningError: If the listener is not currently running.
            ListenerStopError: If the listener does not end within 30 seconds of being
                cancelled.
            ListenerFatalError: If an unhandled exception escapes the listener's
                `on_cancelled` hook, leaving the listener in a fatal state.
        """
        listener = self.get_listener_by_listener_id(listener_id=listener_id)

        await listener._cancel_within_time_limit(blocking=blocking)

        run_async_background_task(
            coroutine=self._events_service.trigger_event(
                event_type=EventType.LISTENER_CANCELLED,
                message=f"Cancelled listener: {listener}",
                data=listener.to_json(),
            )
        )
        self._logger.info("Cancelled listener: {}", listener)
        self._logger.debug("- {!r}", listener)

        return listener
