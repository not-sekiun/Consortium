import uuid
from abc import abstractmethod
from collections.abc import Collection
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    from consortium.api.models.enums import State
    from consortium.api.models.listener_models import ListenerSort
    from consortium.framework.listeners.base_listener import BaseListener


class ListenersServiceProtocol(Protocol):
    """Creates, runs and manages listeners."""

    @abstractmethod
    def get(self, listener_id: str | uuid.UUID) -> BaseListener:
        """Returns a registered listener by its ID.

        Args:
            listener_id: The ID of the listener to retrieve.

        Returns:
            The requested listener.

        Raises:
            ListenerNotFoundError: If no listener with the given ID exists.
        """

    @abstractmethod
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
        """Returns the listeners that match every filter, sorted and then paged.

        Without arguments, every listener is returned, oldest first.

        Args:
            listener_type: Only listeners of this listener type.
            status: Only listeners in this state.
            ids: Only listeners with these IDs. An empty collection matches no
                listeners. IDs that no listener has, and values that are not valid
                UUIDs, are left out.
            id_prefix: Only listeners whose ID starts with this. Case and hyphens do not
                matter. A prefix that no UUID can have matches no listeners.
            search: Only listeners whose name or description contains this text,
                ignoring case. No character is a wildcard.
            sort: The field to sort by, or `-field` for descending. `name` ignores case.
                Listeners with the same value are ordered by ID.
            limit: The most listeners to return. When `None`, all matching listeners are
                returned.
            offset: How many matching listeners to skip, in the order of `sort`.
                Listeners created, deleted or renamed between two calls can shift a
                page.

        Returns:
            The matching listeners. Empty if none match.

        Raises:
            InvalidPageError: If `limit` is below 1 or `offset` is below 0.
        """

    @abstractmethod
    def create(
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
            ListenerCreationParameterTypeError: If `name` or `description` is not a
                string.

        Note that every option validation error above is raised by the template before
        the listener is instantiated, so nothing is registered and no
        `LISTENER_CREATED` event is emitted when one occurs.
        """

    @abstractmethod
    def delete(self, listener_id: str | uuid.UUID) -> None:
        """Deletes a listener.

        The listener must not be running, starting or stopping, and its last run must
        have ended. Emits a `LISTENER_DELETED` event.

        Args:
            listener_id: The ID of the listener to delete.

        Raises:
            ListenerNotFoundError: If no listener with the given ID exists.
            ListenerAlreadyRunningError: If the listener is running, starting or
                stopping, or its last run goes on after it was stopped.
        """

    @abstractmethod
    def update(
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
            MissingRequiredListenerTemplateOptionError: If the listener has no value for
                a required option that a remote provider added to the template after the
                listener was created, and `parameters` does not give one.
            ListenerTemplateValidatingFunctionError: If the creating listener template's
                validating function rejects the updated set of parameters.
        """

    @abstractmethod
    async def start(
        self, listener_id: str | uuid.UUID, blocking: bool = False
    ) -> BaseListener:
        """Starts a registered listener by its ID.

        Emits a `LISTENER_STARTED` event after starting. When its run later ends without
        being stopped or cancelled, a `LISTENER_COMPLETED`, `LISTENER_RUNTIME_ERRORED`
        or `LISTENER_FATAL` event is emitted.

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
                or does not start within its time limit.
            ListenerFatalError: If an unhandled exception escapes the listener's
                `on_started` hook, leaving the listener in a fatal state.
        """

    @abstractmethod
    async def stop(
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
                stop within its time limit.
            ListenerFatalError: If an unhandled exception escapes the listener's
                `on_stopped` hook, leaving the listener in a fatal state.
        """

    @abstractmethod
    async def cancel(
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
            ListenerNotRunningError: If the listener is not currently running, and its
                last run has ended.
            ListenerStopError: If the listener does not end within its time limit of being
                cancelled.
            ListenerFatalError: If an unhandled exception escapes the listener's
                `on_cancelled` hook, leaving the listener in a fatal state.
        """
