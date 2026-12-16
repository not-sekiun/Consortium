"""The server's implementation of the extension-facing server API.

`consortium.framework.services` defines what an extension may ask of the server, as
protocols the extension author reads. The classes here implement those protocols over
the server's own services. They subclass the protocols explicitly, so the type checker
reports any signature that drifts from the published API, and instantiation fails if a
method is missing.

Keep the adapters thin: translate names and shapes, and leave behaviour to the services.
The server's errors already subclass the server API's error classes, so they pass
through unchanged.
"""

import pathlib
import uuid
from typing import TYPE_CHECKING, Any

from consortium.framework.agents import BaseAgentGenerator, BaseAgentTemplate
from consortium.framework.listeners import BaseListener, BaseListenerTemplate
from consortium.framework.services import (
    AgentGeneratorsAPI,
    EventHandler,
    EventsAPI,
    EventType,
    ListenersAPI,
    ReleaseInfo,
    ServerAPI,
)

if TYPE_CHECKING:
    from consortium.server.services.agent_generators_service import (
        AgentGeneratorsService,
    )
    from consortium.server.services.agent_templates_service import (
        AgentTemplatesService,
    )
    from consortium.server.services.events_service import EventsService
    from consortium.server.services.listener_templates_service import (
        ListenerTemplatesService,
    )
    from consortium.server.services.listeners_service import ListenersService
    from consortium.server.services.paths_service import PathsService
    from consortium.server.services.release_service import ReleaseService


class _EventsAdapter(EventsAPI):
    def __init__(self, events_service: EventsService) -> None:
        self._events_service = events_service

    def subscribe(self, event_type: EventType, handler: EventHandler) -> None:
        self._events_service.register_event_handler_to_event_type(
            event_type=event_type, event_handler=handler
        )

    def unsubscribe(self, event_type: EventType, handler: EventHandler) -> None:
        self._events_service.deregister_event_handler_from_event_type(
            event_type=event_type, event_handler=handler
        )


class _ListenersAdapter(ListenersAPI):
    def __init__(
        self,
        listeners_service: ListenersService,
        listener_templates_service: ListenerTemplatesService,
    ) -> None:
        self._listeners_service = listeners_service
        self._listener_templates_service = listener_templates_service

    def get_all(self) -> list[BaseListener]:
        return self._listeners_service.get_all_listeners()

    def get(self, listener_id: str | uuid.UUID) -> BaseListener:
        return self._listeners_service.get_listener_by_listener_id(
            listener_id=listener_id
        )

    def get_all_templates(self) -> list[BaseListenerTemplate]:
        return self._listener_templates_service.get_all_listener_templates()

    def create_from_template(
        self,
        template_id: str | uuid.UUID,
        *,
        parameters: dict[str, Any],
        name: str | None = None,
        description: str = "",
    ) -> BaseListener:
        return self._listeners_service.create_listener_from_listener_template_by_listener_template_id(
            listener_template_id=template_id,
            parameters=parameters,
            name=name,
            description=description,
        )

    async def start(self, listener_id: str | uuid.UUID) -> None:
        await self._listeners_service.start_listener_by_listener_id(
            listener_id=listener_id
        )

    async def stop(self, listener_id: str | uuid.UUID) -> None:
        await self._listeners_service.stop_listener_by_listener_id(
            listener_id=listener_id
        )


class _AgentGeneratorsAdapter(AgentGeneratorsAPI):
    def __init__(
        self,
        agent_generators_service: AgentGeneratorsService,
        agent_templates_service: AgentTemplatesService,
    ) -> None:
        self._agent_generators_service = agent_generators_service
        self._agent_templates_service = agent_templates_service

    def get_all(self) -> list[BaseAgentGenerator]:
        return self._agent_generators_service.get_all_agent_generators()

    def get(self, agent_generator_id: str | uuid.UUID) -> BaseAgentGenerator:
        return self._agent_generators_service.get_agent_generator_by_agent_generator_id(
            agent_generator_id=agent_generator_id
        )

    def get_all_templates(self) -> list[BaseAgentTemplate]:
        return self._agent_templates_service.get_all_agent_templates()

    def create_from_template(
        self,
        template_id: str | uuid.UUID,
        *,
        parameters: dict[str, Any],
        name: str | None = None,
        description: str = "",
    ) -> BaseAgentGenerator:
        return self._agent_generators_service.create_agent_generator_from_agent_template_by_agent_template_id(
            agent_template_id=template_id,
            parameters=parameters,
            name=name,
            description=description,
        )


class ExtensionServerAPI(ServerAPI):
    """The `self.server` every extension is given."""

    def __init__(
        self,
        *,
        events_service: EventsService,
        listeners_service: ListenersService,
        listener_templates_service: ListenerTemplatesService,
        agent_generators_service: AgentGeneratorsService,
        agent_templates_service: AgentTemplatesService,
        release_service: ReleaseService,
        paths_service: PathsService,
    ) -> None:
        self._events = _EventsAdapter(events_service=events_service)
        self._listeners = _ListenersAdapter(
            listeners_service=listeners_service,
            listener_templates_service=listener_templates_service,
        )
        self._agent_generators = _AgentGeneratorsAdapter(
            agent_generators_service=agent_generators_service,
            agent_templates_service=agent_templates_service,
        )
        self._release_service = release_service
        self._paths_service = paths_service

    def __repr__(self) -> str:
        return "ExtensionServerAPI()"

    @property
    def listeners(self) -> ListenersAPI:
        return self._listeners

    @property
    def agent_generators(self) -> AgentGeneratorsAPI:
        return self._agent_generators

    @property
    def events(self) -> EventsAPI:
        return self._events

    @property
    def release(self) -> ReleaseInfo:
        # A copy into the API's own model, so the server's release file model can change
        # without changing what extensions see.
        return ReleaseInfo.model_validate(self._release_service.release.model_dump())

    @property
    def consortium_root(self) -> pathlib.Path:
        return self._paths_service.consortium_root
