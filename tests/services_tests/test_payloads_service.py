import pathlib
import uuid
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from consortium.framework.agents.base_agent_template import BaseAgentTemplate
from consortium.framework.event_hooks import EventType
from consortium.server.database.repository_database import RepositoryDatabase
from consortium.server.exceptions.service_exceptions.agent_templates_service_exceptions import (
    AgentTemplateLabelNotFoundError,
)
from consortium.server.exceptions.service_exceptions.repository_service_exceptions import (
    ResourceNotFoundError,
)
from consortium.server.models.repository_models import RepositoryName
from consortium.server.objects.payload_objects import Payload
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
    agent_templates_service.get_agent_template_by_agent_template_id.return_value = (
        _make_agent_template()
    )
    agent_templates_service.get_agent_template_by_label.side_effect = (
        AgentTemplateLabelNotFoundError(label="test.label")
    )

    reserved_id = service.reserve_resource_id()
    payload = await service.create_payload_file(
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
    assert (
        service.get_payload_by_resource_id(resource_id=str(reserved_id)).resource_id
        == reserved_id
    )

    # Deleting an unknown ID raises without touching existing payloads.
    with pytest.raises(ResourceNotFoundError):
        await service.delete_payload_by_resource_id(resource_id=str(uuid.uuid4()))
    assert len(service.get_all_payloads()) == 1

    await service.delete_payload_by_resource_id(resource_id=str(reserved_id))
    await flush_background_tasks()
    assert service.get_all_payloads() == []
    assert len(events_service.events_of_type(EventType.PAYLOAD_DELETED)) == 1


@pytest.mark.parametrize("template_exists", [True, False])
async def test_payload_resolves_live_agent_template_or_none_when_missing(
    service: PayloadsService,
    agent_templates_service: MagicMock,
    template_exists: bool,
):
    sentinel_template = _make_agent_template(label="test.label")
    agent_templates_service.get_agent_template_by_agent_template_id.return_value = (
        sentinel_template
    )
    if template_exists:
        agent_templates_service.get_agent_template_by_label.return_value = (
            sentinel_template
        )
    else:
        agent_templates_service.get_agent_template_by_label.side_effect = (
            AgentTemplateLabelNotFoundError(label="test.label")
        )

    await service.create_payload_file(
        agent_template_id="ignored-by-mock",
        build_parameters={},
        content="payload-bytes",
    )
    payload = service.get_all_payloads()[0]
    assert payload.resolved_agent_template is (
        sentinel_template if template_exists else None
    )
    sentinel_template.to_json.return_value = {"label": "test.label"}
    serialized = await payload.to_json()
    assert serialized["data"]["resolved_agent_template"] == (
        {"label": "test.label"} if template_exists else None
    )


async def test_update_payload_with_agent_template_id_defaults_omitted_params_to_empty(
    service: PayloadsService,
    agent_templates_service: MagicMock,
):
    agent_templates_service.get_agent_template_by_agent_template_id.return_value = (
        _make_agent_template()
    )
    created = await service.create_payload_file(
        agent_template_id="ignored-by-mock",
        build_parameters={"foo": "bar"},
        content="payload-bytes",
        payload_data={"baz": 1},
    )

    updated = await service.update_payload_by_resource_id(
        resource_id=str(created.resource_id),
        agent_template_id="ignored-by-mock",
    )

    assert updated.data["build_parameters"] == {"defaulted": True}
    assert updated.data["payload_data"] == {}
    assert updated.data["agent_template"] == {
        "label": "test.label",
        "name": "Test Template",
    }
