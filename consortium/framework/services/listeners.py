import uuid
from abc import abstractmethod
from typing import TYPE_CHECKING, Any, Protocol

# Imported for annotations only, so importing the server API never imports listener
# code (which still depends on server internals) at runtime.
if TYPE_CHECKING:
    from consortium.framework.listeners import BaseListener, BaseListenerTemplate


class ListenersAPI(Protocol):
    """Create, find, start and stop listeners from an extension.

    Reach it as `self.server.listeners`. A listener is created from a listener
    template, which a loaded listener profile provides; the template checks the
    parameters before anything is created.

    IDs can be passed as a `uuid.UUID` or as its string form.

    Example:
        ```python
        template = next(
            t for t in self.server.listeners.get_all_templates()
            if t.label == "consortium.listeners.http"
        )
        listener = self.server.listeners.create_from_template(
            template.listener_template_id,
            parameters={"port": 8080},
            name="http-8080",
        )
        await self.server.listeners.start(listener.listener_id)
        ```
    """

    @abstractmethod
    def get_all(self) -> list[BaseListener]:
        """Return every listener on the server, running or not.

        Returns:
            The listeners, in the order they were added. Empty if there are none.
        """

    @abstractmethod
    def get(self, listener_id: str | uuid.UUID) -> BaseListener:
        """Return the listener with the given ID.

        Args:
            listener_id: The listener's `listener_id`.

        Raises:
            NotFoundError: If no listener has that ID.
        """

    @abstractmethod
    def get_all_templates(self) -> list[BaseListenerTemplate]:
        """Return the listener templates of every loaded listener profile.

        A template's `label` is stable across restarts, unlike its
        `listener_template_id`, so look templates up by label when the choice is saved
        or configured.

        Returns:
            The templates. Empty if no listener profile is loaded.
        """

    @abstractmethod
    def create_from_template(
        self,
        template_id: str | uuid.UUID,
        *,
        parameters: dict[str, Any],
        name: str | None = None,
        description: str = "",
    ) -> BaseListener:
        """Create a listener from a listener template and add it to the server.

        The listener is created stopped: call [`start`][consortium.framework.services.ListenersAPI.start]
        to run it. Emits a `LISTENER_CREATED` event.

        The template validates `parameters` first. If it rejects them, nothing is
        created and no event is emitted.

        Args:
            template_id: The `listener_template_id` of the template to create from.
            parameters: The template's option values, by option name.
            name: A display name. A random readable name is generated if omitted.
            description: A free-text description.

        Returns:
            The new listener.

        Raises:
            NotFoundError: If no listener template has that ID.
            ListenerTemplateOptionError: If the template rejects `parameters`: a
                required option is missing, an option is unknown, a value is invalid,
                or the template's own validation fails. The subclass and message say
                which.
        """

    @abstractmethod
    async def start(self, listener_id: str | uuid.UUID) -> None:
        """Start a listener.

        Returns after the listener's `on_started()` hook has run, without waiting for
        its main loop to begin. Emits a `LISTENER_STARTED` event.

        Args:
            listener_id: The listener's `listener_id`.

        Raises:
            NotFoundError: If no listener has that ID.
            ListenerAlreadyRunningError: If the listener is already running.
            ListenerStartError: If the listener fails to start.
            ListenerFatalError: If the listener's own start-up code raised, leaving it
                in a fatal state.
        """

    @abstractmethod
    async def stop(self, listener_id: str | uuid.UUID) -> None:
        """Stop a running listener.

        Emits a `LISTENER_STOPPED` event. The listener stays on the server and can be
        started again.

        Args:
            listener_id: The listener's `listener_id`.

        Raises:
            NotFoundError: If no listener has that ID.
            ListenerNotRunningError: If the listener is not running.
            ListenerStopError: If the listener fails to stop cleanly.
            ListenerFatalError: If the listener's own shutdown code raised, leaving it
                in a fatal state.
        """


__all__ = ["ListenersAPI"]
