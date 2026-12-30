import uuid
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from consortium.api.models.enums import AgentStatus, EventType
from consortium.framework._core.runnables import State
from consortium.framework.object_exceptions.agent_object_exceptions import (
    AgentCreationParameterTypeError,
    AgentTypeResolutionError,
)
from consortium.framework.service_exceptions.agent_handlers_service_exceptions import (
    AgentHandlerNotFoundError,
)
from consortium.framework.service_exceptions.repository_service_exceptions import (
    ResourceNotFoundError,
)
from consortium.server.models.server_models import ExtensionTimeoutsConfigModel
from consortium.server.services.agents_service import AgentsService
from tests.services_tests.conftest import RecordingEventsService, flush_background_tasks

pytestmark = pytest.mark.anyio

# The AGENT_CHECKED_IN payload used to be serialized before the check-in timestamp and
# status were written, so anything driven off the event stream lagged a check-in behind.
# The agent is updated first now, so the emitted payload describes this check-in.


def _agents_service(events_service: RecordingEventsService) -> AgentsService:
    return AgentsService(
        events_service=events_service,
        task_execution_service=MagicMock(),
        listeners_service=MagicMock(),
        payloads_service=MagicMock(),
        agent_handlers_service=MagicMock(),
        extension_timeouts=ExtensionTimeoutsConfigModel(),
    )


async def test_the_checked_in_event_describes_this_check_in():
    events = RecordingEventsService()
    service = _agents_service(events_service=events)
    agent = await service.register(
        listener_id=uuid.uuid4(), agent_type="mock_alpha", endpoint="127.0.0.1"
    )
    before = agent.to_json()["datetime_last_checked_in"]

    service.check_in(agent_id=agent.agent_id)
    await flush_background_tasks()

    [event] = events.events_of_type(EventType.AGENT_CHECKED_IN)
    assert event.data == agent.to_json()
    assert event.data["datetime_last_checked_in"] != before


async def test_the_updated_event_describes_what_changed_and_is_not_sent_otherwise():
    events = RecordingEventsService()
    service = _agents_service(events_service=events)
    agent = await service.register(
        listener_id=uuid.uuid4(), agent_type="mock_alpha", name="ALPHA"
    )

    service.update(agent_id=agent.agent_id, name="ALPHA", description="")
    await flush_background_tasks()
    assert events.events_of_type(EventType.AGENT_UPDATED) == []

    service.update(agent_id=agent.agent_id, name="ALPHA", description="first")
    await flush_background_tasks()
    [event] = events.events_of_type(EventType.AGENT_UPDATED)
    assert event.data == {
        "agent": agent.to_json(),
        "updated": {"description": {"old": "", "new": "first"}},
    }


# An agent that cannot be tied to an agent type could never be tasked, so registration
# refuses it and nothing is registered.
@pytest.mark.parametrize(
    ("details", "error"),
    [
        ({}, AgentTypeResolutionError),
        ({"agent_type": "unknown"}, AgentTypeResolutionError),
        ({"payload_id": uuid.uuid4()}, AgentTypeResolutionError),
        ({"agent_type": "unknown", "pid": "abc"}, AgentCreationParameterTypeError),
    ],
    ids=["no-identifier", "unknown-type", "unknown-payload", "invalid-field"],
)
async def test_an_agent_that_cannot_be_described_is_not_registered(details, error):
    payloads_service = MagicMock()
    payloads_service.get.side_effect = ResourceNotFoundError(resource_id="unknown")
    agent_handlers_service = MagicMock()
    agent_handlers_service.get_by_agent_type.side_effect = AgentHandlerNotFoundError(
        extension_id="unknown"
    )
    service = AgentsService(
        events_service=RecordingEventsService(),
        task_execution_service=MagicMock(),
        listeners_service=MagicMock(),
        payloads_service=payloads_service,
        agent_handlers_service=agent_handlers_service,
        extension_timeouts=ExtensionTimeoutsConfigModel(),
    )

    with pytest.raises(error):
        await service.register(listener_id=uuid.uuid4(), **details)

    assert service.get_all() == []


# A listener with a wire format of its own can pass text that no client could be sent.
@pytest.mark.parametrize(
    "details",
    [{"hostname": "h\ud800"}, {"agent_data": {"a": ["h\ud800"]}}],
    ids=["field", "agent-data"],
)
async def test_an_agent_with_text_that_cannot_be_encoded_is_not_registered(details):
    service = _agents_service(events_service=RecordingEventsService())

    with pytest.raises(AgentCreationParameterTypeError):
        await service.register(
            listener_id=uuid.uuid4(), agent_type="mock_alpha", **details
        )

    assert service.get_all() == []


async def test_changing_a_serialized_agent_does_not_change_the_agent():
    service = _agents_service(events_service=RecordingEventsService())
    agent = await service.register(
        listener_id=uuid.uuid4(),
        agent_type="mock_alpha",
        agent_data={"hosts": ["a"]},
    )

    agent.to_json()["agent_data"]["hosts"].append("b")

    assert agent.agent_data == {"hosts": ["a"]}


async def test_agent_list_filters_searches_and_sorts_by_its_fields():
    running, stopped = uuid.uuid4(), uuid.uuid4()
    listeners = {
        str(listener_id): SimpleNamespace(
            listener_id=listener_id,
            status=SimpleNamespace(state=state),
            _start_count=1,
            to_json_reference=dict,
        )
        for listener_id, state in ((running, State.RUNNING), (stopped, State.STOPPED))
    }
    listeners_service = MagicMock()
    listeners_service.get.side_effect = lambda listener_id: listeners[str(listener_id)]
    agent_handlers_service = MagicMock()
    agent_handlers_service.get_by_agent_type.side_effect = lambda agent_type: (
        SimpleNamespace(agent_type=agent_type, capabilities={}, hooks=())
    )
    service = AgentsService(
        events_service=RecordingEventsService(),
        task_execution_service=MagicMock(),
        listeners_service=listeners_service,
        payloads_service=MagicMock(),
        agent_handlers_service=agent_handlers_service,
        extension_timeouts=ExtensionTimeoutsConfigModel(),
    )
    first = await service.register(
        listener_id=running,
        agent_type="mock_alpha",
        name="zulu",
        description="first agent",
        hostname="dc01",
        user="root",
        remote_ip="203.0.113.1",
        local_ip="10.0.0.1",
    )
    second = await service.register(
        listener_id=stopped, agent_type="mock_beta", name="alpha"
    )
    service.check_in(agent_id=first.agent_id)

    for filters, expected in (
        ({}, [first, second]),
        ({"agent_type": "mock_beta"}, [second]),
        ({"status": AgentStatus.ACTIVE}, [first]),
        ({"status": AgentStatus.ORPHANED}, [second]),
        ({"listener_id": str(stopped).upper()}, [second]),
        ({"listener_id": "not-a-uuid"}, []),
        ({"search": "ZUL"}, [first]),
        ({"search": "first"}, [first]),
        ({"search": "DC01"}, [first]),
        ({"search": "root"}, [first]),
        ({"search": "203.0.113"}, [first]),
        ({"search": "10.0.0"}, [first]),
        ({"sort": "-datetime_first_checked_in"}, [second, first]),
        ({"sort": "datetime_last_checked_in"}, [second, first]),
        ({"sort": "name"}, [second, first]),
        ({"ids": [second.agent_id]}, [second]),
        ({"id_prefix": str(first.agent_id)}, [first]),
        ({"limit": 1, "offset": 1}, [second]),
    ):
        assert service.get_all(**filters) == expected, filters
