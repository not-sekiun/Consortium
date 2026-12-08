import uuid
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from consortium.server.exceptions.service_exceptions.agent_generators_service_exceptions import (
    AgentGeneratorAlreadyExistsError,
)
from consortium.server.services.agent_generators_service import AgentGeneratorsService
from tests.services_tests.conftest import RecordingEventsService

pytestmark = pytest.mark.anyio

# `create` used to write into the registry unconditionally while `add` guarded against a
# duplicate ID, so the two registration paths enforced different invariants: a colliding
# ID silently replaced a live generator instead of being rejected.


@pytest.fixture
def templates():
    # The agent templates service, with one template that creates whichever generator
    # a test puts in `next_generator`.
    templates = MagicMock(spec=["get_agent_template_by_agent_template_id"])
    templates.next_generator = None
    template = MagicMock(spec=["create_agent_generator"])
    template.create_agent_generator.side_effect = lambda **_: templates.next_generator
    templates.get_agent_template_by_agent_template_id.return_value = template
    return templates


@pytest.fixture
def service(templates):
    return AgentGeneratorsService(
        agent_templates_service=templates, events_service=RecordingEventsService()
    )


def _generator(agent_generator_id: uuid.UUID | None = None):
    generator_id = agent_generator_id or uuid.uuid4()
    return SimpleNamespace(
        agent_generator_id=generator_id,
        to_json=lambda: {"agent_generator_id": str(generator_id)},
    )


def _create(service):
    return service.create_agent_generator_from_agent_template_by_agent_template_id(
        agent_template_id=uuid.uuid4(), parameters={}
    )


async def test_a_created_generator_is_registered(service, templates):
    templates.next_generator = generator = _generator()

    assert _create(service) is generator
    assert (
        service.get_agent_generator_by_agent_generator_id(
            agent_generator_id=generator.agent_generator_id
        )
        is generator
    )


async def test_creating_a_generator_with_a_live_id_is_refused(service, templates):
    existing = _generator()
    service.add_agent_generator(agent_generator=existing)
    templates.next_generator = _generator(existing.agent_generator_id)

    with pytest.raises(AgentGeneratorAlreadyExistsError):
        _create(service)

    assert service.get_all_agent_generators() == [existing]
