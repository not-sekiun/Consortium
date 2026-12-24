import pathlib
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from consortium.framework.agents.base_agent_template import BaseAgentTemplate
from consortium.framework.event_hooks import EventType
from consortium.server.database.repository_database import RepositoryDatabase
from consortium.server.exceptions.infrastructure_exceptions.database_exceptions import (
    BaseDatabaseError,
)
from consortium.server.exceptions.service_exceptions.agent_templates_service_exceptions import (
    AgentTemplateLabelNotFoundError,
)
from consortium.server.exceptions.service_exceptions.repository_service_exceptions import (
    RepositoryDatabaseError,
)
from consortium.server.models.repository_models import RepositoryName
from consortium.server.services.agent_templates_service import AgentTemplatesService
from consortium.server.services.artifacts_service import ArtifactsService
from consortium.server.services.assets_service import AssetsService
from consortium.server.services.payloads_service import PayloadsService
from consortium.server.services.repository_service import RepositoryService
from tests.archive_helpers import zip_bytes
from tests.services_tests.conftest import (
    RecordingEventsService,
    flush_background_tasks,
)

pytestmark = pytest.mark.anyio

# Assets, artifacts and payloads expose the same create/add surface over a repository.
# The repository mechanics (move/copy, rollback, concurrency) are tested once in the
# repository tests; this file pins what each wrapping service adds on top: the created
# event, and that a failed placement neither emits it nor loses the caller's source.


@dataclass
class _ResourceService:
    service: Any
    events: RecordingEventsService
    prefix: str  # method name stem, e.g. "asset" for create_asset_file
    created_event: EventType
    extra_kwargs: dict[str, Any]  # arguments only payloads require

    def method(self, verb: str, shape: str):
        return getattr(self.service, f"{verb}_{self.prefix}_{shape}")

    def all_resources(self) -> list:
        return getattr(self.service, f"get_all_{self.prefix}s")()


def _assets(repo: RepositoryService, events: RecordingEventsService):
    return _ResourceService(
        service=AssetsService(
            events_service=events,
            repository_service=repo,
            user_accounts_service=MagicMock(
                spec=["get_user_account_by_user_account_id"]
            ),
        ),
        events=events,
        prefix="asset",
        created_event=EventType.ASSET_CREATED,
        extra_kwargs={},
    )


def _artifacts(repo: RepositoryService, events: RecordingEventsService):
    return _ResourceService(
        service=ArtifactsService(
            events_service=events,
            repository_service=repo,
            agents_service=MagicMock(spec=["get_agent_by_agent_id"]),
        ),
        events=events,
        prefix="artifact",
        created_event=EventType.ARTIFACT_CREATED,
        extra_kwargs={},
    )


def _payloads(repo: RepositoryService, events: RecordingEventsService):
    agent_template = MagicMock(spec=BaseAgentTemplate)
    agent_template.agent_type = "test_type"
    agent_template.label = "test.label"
    agent_template.name = "Test Template"
    agent_template.create_agent_generator.side_effect = lambda parameters: (
        SimpleNamespace(parameters=parameters or {})
    )
    agent_templates_service = MagicMock(spec=AgentTemplatesService)
    agent_templates_service.get_agent_template_by_agent_template_id.return_value = (
        agent_template
    )
    agent_templates_service.get_agent_template_by_label.side_effect = (
        AgentTemplateLabelNotFoundError(label="test.label")
    )
    return _ResourceService(
        service=PayloadsService(
            events_service=events,
            repository_service=repo,
            agent_templates_service=agent_templates_service,
        ),
        events=events,
        prefix="payload",
        created_event=EventType.PAYLOAD_CREATED,
        extra_kwargs={"agent_template_id": "template-id", "build_parameters": {}},
    )


@pytest.fixture(params=[_assets, _artifacts, _payloads], ids=lambda f: f.__name__[1:])
def resources(
    request, tmp_path: pathlib.Path, repository_database: RepositoryDatabase
) -> _ResourceService:
    repo_dir = tmp_path / "repository"
    repo_dir.mkdir()
    return request.param(
        RepositoryService(
            repository_directory_path=repo_dir,
            repository_database=repository_database,
            repository_name=RepositoryName(request.param.__name__[1:]),
        ),
        RecordingEventsService(),
    )


# Each operation builds the keyword arguments for one create/add call and returns the
# source path it hands over (None for create, which writes fresh content).
def _operation_kwargs(operation: str, source: pathlib.Path) -> tuple[str, str, dict]:
    verb, shape, *mode = operation.split("_")
    if verb == "create":
        if shape == "file":
            return verb, shape, {"content": b"content"}
        return (
            verb,
            shape,
            {
                "content": zip_bytes({"inner.txt": b"inner"}),
                "archive_file_format": "zip",
            },
        )
    if shape == "file":
        source.write_text("original")
    else:
        source.mkdir()
        (source / "inner.txt").write_text("original")
    return verb, shape, {"path": source, "copy": mode == ["copy"]}


def _source_content(source: pathlib.Path, shape: str) -> str:
    return (source / "inner.txt" if shape == "directory" else source).read_text()


_OPERATIONS = [
    "create_file",
    "create_directory",
    "add_file_move",
    "add_file_copy",
    "add_directory_move",
    "add_directory_copy",
]


@pytest.mark.parametrize("operation", _OPERATIONS)
async def test_create_and_add_register_the_resource_and_emit_created_event(
    resources: _ResourceService, tmp_path: pathlib.Path, operation: str
):
    source = tmp_path / "source"
    verb, shape, kwargs = _operation_kwargs(operation, source)

    resource = await resources.method(verb, shape)(
        **resources.extra_kwargs, name="named", **kwargs
    )
    await flush_background_tasks()

    assert [r.resource_id for r in resources.all_resources()] == [resource.resource_id]
    assert resource.name == "named"
    assert len(resources.events.events_of_type(resources.created_event)) == 1
    if verb == "add":
        # Move hands the source over to the repository; copy leaves it in place.
        assert source.exists() is kwargs["copy"]


@pytest.mark.parametrize("operation", _OPERATIONS)
async def test_failed_placement_emits_no_event_and_keeps_source_and_reservation(
    resources: _ResourceService,
    repository_database: RepositoryDatabase,
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    operation: str,
):
    source = tmp_path / "source"
    verb, shape, kwargs = _operation_kwargs(operation, source)
    reserved = resources.service.reserve_resource_id()

    with monkeypatch.context() as patched:
        patched.setattr(
            repository_database,
            "create_resource",
            AsyncMock(side_effect=BaseDatabaseError(message="injected db failure")),
        )
        with pytest.raises(RepositoryDatabaseError):
            await resources.method(verb, shape)(
                **resources.extra_kwargs, resource_id=reserved, **kwargs
            )
    await flush_background_tasks()

    assert resources.all_resources() == []
    assert resources.events.events == []
    if verb == "add":
        assert _source_content(source, shape) == "original"

    # The reservation survives the failure, so the caller can retry with the same ID.
    retried = await resources.method("create", "file")(
        **resources.extra_kwargs, content=b"retry", resource_id=reserved
    )
    assert str(retried.resource_id) == str(reserved)
