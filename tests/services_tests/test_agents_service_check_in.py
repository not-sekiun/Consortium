import uuid
from unittest.mock import MagicMock

import pytest

from consortium.framework.event_hooks.event_type import EventType
from consortium.server.services.agents_service import AgentsService
from tests.services_tests.conftest import RecordingEventsService, flush_background_tasks

pytestmark = pytest.mark.anyio

# The AGENT_CHECKED_IN payload used to be serialized before the check-in timestamp and
# status were written, so anything driven off the event stream lagged a check-in behind.
# The agent is updated first now, so the emitted payload describes this check-in.


async def test_the_checked_in_event_describes_this_check_in():
    events = RecordingEventsService()
    service = AgentsService(
        events_service=events,
        tasks_service=MagicMock(),
        task_runtime_service=MagicMock(),
        listeners_service=MagicMock(),
        payloads_service=MagicMock(),
        c2_types_service=MagicMock(),
        get_component_services=MagicMock(),
    )
    agent = service.register_agent(
        listener_id=uuid.uuid4(), agent_type="mock_alpha", endpoint="127.0.0.1"
    )
    before = agent.to_json()["datetime_last_checked_in"]

    service.check_in_agent_by_agent_id(agent_id=agent.agent_id)
    await flush_background_tasks()

    [event] = events.events_of_type(EventType.AGENT_CHECKED_IN)
    assert event.data == agent.to_json()
    assert event.data["datetime_last_checked_in"] != before
