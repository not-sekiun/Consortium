import uuid
from abc import abstractmethod
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from consortium.framework.event_hooks.base_event_hook import BaseEventHook


class EventHooksServiceProtocol(Protocol):
    """Gives access to the loaded event hooks."""

    @abstractmethod
    def get_event_hook_by_event_hook_id(
        self, event_hook_id: str | uuid.UUID
    ) -> BaseEventHook:
        """Returns a loaded event hook by its ID.

        Args:
            event_hook_id: The ID of the event hook to retrieve.

        Returns:
            The requested event hook.

        Raises:
            EventHookNotFoundError: If no event hook with the given ID is registered.
        """

    @abstractmethod
    def get_all_event_hooks(self) -> list[BaseEventHook]:
        """Returns all currently loaded event hooks.

        Returns:
            A list of all loaded event hooks. Empty if none are
                loaded.
        """
