import uuid
from collections.abc import Collection

from loguru import logger

from consortium.api.models.extension_models import ExtensionSort
from consortium.framework._core.logger_type import LoggerType
from consortium.framework.event_hooks.base_event_hook import BaseEventHook
from consortium.framework.services.event_hooks_service import (
    EventHooksServiceProtocol,
)
from consortium.server.services.extensions.extension_registry import (
    ExtensionRegistry,
)
from consortium.server.services.extensions.kinds.event_hook_kind import EventHookKind
from consortium.server.utils.collection_utils import filter_sort_and_page_items
from consortium.server.utils.error_utils import (
    log_and_propagate_error_on_service_method,
)


# A typed view over the event hooks in the shared extension registry. The extensions
# service is the only thing that loads and unloads extensions.
class EventHooksService(EventHooksServiceProtocol):
    def __init__(
        self,
        extension_registry: ExtensionRegistry,
        event_hook_kind: EventHookKind,
    ) -> None:
        self._extension_registry = extension_registry
        self._event_hook_kind = event_hook_kind
        self._logger = logger.bind(
            logger_name=str(self), logger_type=LoggerType.SERVICE_LOGGER
        )
        self._logger.debug(f"Started {self}")

    def __str__(self) -> str:
        return "Event Hooks Service"

    def __repr__(self) -> str:
        return "EventHooksService()"

    @log_and_propagate_error_on_service_method
    def get(self, event_hook_id: str | uuid.UUID) -> BaseEventHook:
        event_hook = self._extension_registry.get_extension_by_id(
            self._event_hook_kind, event_hook_id
        )
        self._logger.debug(f"Retrieved event hook: {event_hook!r}")
        return event_hook

    @log_and_propagate_error_on_service_method
    def get_all(
        self,
        ids: Collection[str | uuid.UUID] | None = None,
        id_prefix: str | None = None,
        search: str | None = None,
        sort: ExtensionSort = "label",
        limit: int | None = None,
        offset: int | None = None,
    ) -> list[BaseEventHook]:
        event_hooks = self._extension_registry.get_extensions(self._event_hook_kind)
        event_hooks = filter_sort_and_page_items(
            items=event_hooks,
            get_id=lambda event_hook: event_hook.event_hook_id,
            get_search_texts=lambda event_hook: (
                event_hook.label,
                event_hook.name,
                event_hook.description,
            ),
            sort_keys={
                "label": lambda event_hook: event_hook.label,
                "name": lambda event_hook: event_hook.name,
            },
            ids=ids,
            id_prefix=id_prefix,
            search=search,
            sort=sort,
            limit=limit,
            offset=offset,
        )
        self._logger.debug("Retrieved event hooks ({} retrieved)", len(event_hooks))
        return event_hooks
