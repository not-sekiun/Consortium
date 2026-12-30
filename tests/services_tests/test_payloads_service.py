import pathlib
import uuid
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from consortium.framework.agents.base_agent_template import BaseAgentTemplate
from consortium.framework.event_hooks import EventType
from consortium.framework.service_exceptions.agent_templates_service_exceptions import (
    AgentTemplateLabelNotFoundError,
)
from consortium.framework.service_exceptions.repository_service_exceptions import (
    ResourceNotFoundError,
)
from consortium.server.database.repository_database import RepositoryDatabase
from consortium.server.models.repository_models import RepositoryName
from consortium.server.objects.payload_objects import Payload
from consortium.server.services.agent_templates_payloads_service import (
    AgentTemplatesPayloadsService,
)
from consortium.server.services.agent_templates_service import AgentTemplatesService
from consortium.server.services.payloads_service import PayloadsService
from consortium.server.services.repository_service import RepositoryService
from tests.services_tests.conftest import (
    RecordingEventsService,
    flush_background_tasks,
)

pytestmark = pytest.mark.anyio


@pytest.fixture
def repo_dir(tmp_path: pathlib.Path) -> pathlib.Path:
    d = tmp_path / "payloads_repo"
    d.mkdir()
    return d


@pytest.fixture
def repo_service(
    repo_dir: pathlib.Path, repository_database: RepositoryDatabase
) -> RepositoryService:
    return RepositoryService(
        repository_directory_path=repo_dir,
        repository_database=repository_database,
        repository_name=RepositoryName.PAYLOADS,
    )


@pytest.fixture
def events_service() -> RecordingEventsService:
    return RecordingEventsService()


@pytest.fixture
def agent_templates_service() -> MagicMock:
    return MagicMock(spec=AgentTemplatesService)


@pytest.fixture
def service(
    events_service: RecordingEventsService,
    repo_service: RepositoryService,
    agent_templates_service: MagicMock,
) -> PayloadsService:
    return PayloadsService(
        events_service=events_service,
        repository_service=repo_service,
        agent_templates_service=agent_templates_service,
    )


def _make_agent_template(
    label: str = "test.label", name: str = "Test Template"
) -> MagicMock:
    agent_template = MagicMock(spec=BaseAgentTemplate)
    agent_template.label = label
    agent_template.name = name
    agent_template.agent_type = "test_type"
    # As the real template does: the generator holds a copy with the defaults filled in.
    agent_template.create_agent_generator.side_effect = lambda parameters: (
        SimpleNamespace(parameters={"defaulted": True} | (parameters or {}))
    )
    return agent_template


async def test_payload_create_get_and_delete_lifecycle_emits_events(
    service: PayloadsService,
    events_service: RecordingEventsService,
    agent_templates_service: MagicMock,
):
    agent_templates_service.get.return_value = _make_agent_template()
    agent_templates_service.get_by_label.side_effect = AgentTemplateLabelNotFoundError(
        label="test.label"
    )

    reserved_id = service.reserve_id()
    payload = await service.create_file(
        agent_template_id="ignored-by-mock",
        build_parameters={"foo": "bar"},
        content="payload-bytes",
        payload_data={"baz": 1},
        resource_id=reserved_id,
    )
    await flush_background_tasks()

    assert isinstance(payload, Payload)
    assert str(payload.resource_id) == str(reserved_id)
    assert payload.data["agent_template"] == {
        "label": "test.label",
        "name": "Test Template",
    }
    assert payload.data["build_parameters"] == {"defaulted": True, "foo": "bar"}
    assert payload.data["payload_data"] == {"baz": 1}
    assert len(events_service.events_of_type(EventType.PAYLOAD_CREATED)) == 1
    assert service.get(resource_id=str(reserved_id)).resource_id == reserved_id

    # Deleting an unknown ID raises without touching existing payloads.
    with pytest.raises(ResourceNotFoundError):
        await service.delete(resource_id=str(uuid.uuid4()))
    assert len(service.get_all()) == 1

    await service.delete(resource_id=str(reserved_id))
    await flush_background_tasks()
    assert service.get_all() == []
    assert len(events_service.events_of_type(EventType.PAYLOAD_DELETED)) == 1


@pytest.mark.parametrize("template_exists", [True, False])
async def test_payload_resolves_live_agent_template_or_none_when_missing(
    service: PayloadsService,
    agent_templates_service: MagicMock,
    template_exists: bool,
):
    sentinel_template = _make_agent_template(label="test.label")
    agent_templates_service.get.return_value = sentinel_template
    if template_exists:
        agent_templates_service.get_by_label.return_value = sentinel_template
    else:
        agent_templates_service.get_by_label.side_effect = (
            AgentTemplateLabelNotFoundError(label="test.label")
        )

    await service.create_file(
        agent_template_id="ignored-by-mock",
        build_parameters={},
        content="payload-bytes",
    )
    payload = service.get_all()[0]
    assert payload.resolved_agent_template is (
        sentinel_template if template_exists else None
    )
    # A reference to the template, not the whole of it.
    sentinel_template.to_json_reference.return_value = {"label": "test.label"}
    serialized = await payload.to_json()
    assert serialized["data"]["resolved_agent_template"] == (
        {"label": "test.label"} if template_exists else None
    )


async def test_update_payload_with_agent_template_id_defaults_omitted_params_to_empty(
    service: PayloadsService,
    agent_templates_service: MagicMock,
):
    agent_templates_service.get.return_value = _make_agent_template()
    created = await service.create_file(
        agent_template_id="ignored-by-mock",
        build_parameters={"foo": "bar"},
        content="payload-bytes",
        payload_data={"baz": 1},
    )

    updated = await service.update(
        resource_id=str(created.resource_id),
        agent_template_id="ignored-by-mock",
    )

    assert updated.data["build_parameters"] == {"defaulted": True}
    assert updated.data["payload_data"] == {}
    assert updated.data["agent_template"] == {
        "label": "test.label",
        "name": "Test Template",
    }


# An agent generator may rename a payload of another agent template. It must not take it
# over: the payload still says which template and parameters it was built from.
async def test_a_template_updates_the_payload_of_another_without_changing_its_data(
    service: PayloadsService, agent_templates_service: MagicMock
):
    agent_templates_service.get.return_value = _make_agent_template(label="first")
    first = AgentTemplatesPayloadsService(
        agent_template_id=uuid.uuid4(), payloads_service=service
    )
    payload = await first.create_file(
        build_parameters={"key": "value"},
        content=b"payload",
        name="old",
        description="kept",
    )

    agent_templates_service.get.return_value = _make_agent_template(label="second")
    second = AgentTemplatesPayloadsService(
        agent_template_id=uuid.uuid4(), payloads_service=service
    )
    updated = await second.update(payload_id=payload.resource_id, name="new")

    assert (updated.name, updated.description) == ("new", "kept")
    assert updated.data == payload.data
    assert second.get(payload_id=payload.resource_id).name == "new"


async def test_payload_list_filters_searches_and_sorts_by_its_fields(
    service: PayloadsService, agent_templates_service: MagicMock
):
    templates = [_make_agent_template(), _make_agent_template()]
    templates[1].agent_type = "other_type"
    agent_templates_service.get.side_effect = templates
    first = await service.create_file(
        agent_template_id=uuid.uuid4(),
        build_parameters={},
        content="1",
        name="zulu",
        description="first build",
    )
    second = await service.create_file(
        agent_template_id=uuid.uuid4(),
        build_parameters={},
        content="2",
        name="alpha",
        description="second build",
    )

    both = [first.resource_id, second.resource_id]

    def listed(**filters):
        return [item.resource_id for item in service.get_all(**filters)]

    for filters, expected in (
        ({}, both),
        ({"agent_type": "other_type"}, both[1:]),
        ({"search": "ZUL"}, both[:1]),
        ({"search": "second"}, both[1:]),
        ({"sort": "-datetime_created"}, both[::-1]),
        ({"sort": "name"}, both[::-1]),
        ({"ids": both[1:]}, both[1:]),
        ({"id_prefix": str(both[0])}, both[:1]),
        ({"limit": 1, "offset": 1}, both[1:]),
    ):
        assert listed(**filters) == expected, filters


def test_the_agent_templates_view_lists_payloads_with_the_parameters_given():
    payloads_service = MagicMock(spec=PayloadsService)
    view = AgentTemplatesPayloadsService(
        agent_template_id=uuid.uuid4(), payloads_service=payloads_service
    )
    parameters = {
        "agent_type": "test_type",
        "ids": [uuid.uuid4()],
        "id_prefix": "3fa8",
        "search": "agent",
        "sort": "-name",
        "limit": 5,
        "offset": 1,
    }

    assert view.get_all(**parameters) is payloads_service.get_all.return_value

    payloads_service.get_all.assert_called_once_with(**parameters)
