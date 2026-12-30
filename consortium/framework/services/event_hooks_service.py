import uuid
from abc import abstractmethod
from collections.abc import Collection
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from consortium.api.models.extension_models import ExtensionSort
    from consortium.framework.event_hooks.base_event_hook import BaseEventHook


class EventHooksServiceProtocol(Protocol):
    """Gives access to the loaded event hooks."""

    @abstractmethod
    def get(self, event_hook_id: str | uuid.UUID) -> BaseEventHook:
        """Returns a loaded event hook by its ID.

        Args:
            event_hook_id: The ID of the event hook to retrieve.

        Returns:
            The requested event hook.

        Raises:
            EventHookNotFoundError: If no event hook with the given ID is registered.
        """

    @abstractmethod
    def get_all(
        self,
        ids: Collection[str | uuid.UUID] | None = None,
        id_prefix: str | None = None,
        search: str | None = None,
        sort: ExtensionSort = "label",
        limit: int | None = None,
        offset: int | None = None,
    ) -> list[BaseEventHook]:
        """Returns the loaded event hooks that match every filter, sorted and then
        paged.

        Without arguments, every loaded event hook is returned, ordered by label.

        Args:
            ids: Only event hooks with these IDs. An empty collection matches no event
                hooks. IDs that no event hook has, and values that are not valid UUIDs,
                are left out.
            id_prefix: Only event hooks whose ID starts with this. Case and hyphens do
                not matter. A prefix that no UUID can have matches no event hooks.
            search: Only event hooks whose label, name or description contains this
                text, ignoring case. No character is a wildcard.
            sort: The field to sort by, or `-field` for descending. `label` and `name`
                each ignores case. Event hooks with the same value are ordered by ID.
            limit: The most event hooks to return. When `None`, all matching event hooks
                are returned.
            offset: How many matching event hooks to skip, in the order of `sort`. Event
                hooks loaded or unloaded between two calls can shift a page.

        Returns:
            The matching event hooks. Empty if none match.

        Raises:
            InvalidPageError: If `limit` is below 1 or `offset` is below 0.
        """
