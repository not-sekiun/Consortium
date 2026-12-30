import pathlib
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from consortium.framework.event_hooks import EventType
from consortium.framework.object_exceptions.repository_object_exceptions import (
    RepositoryResourceFileSystemError,
)
from consortium.framework.service_exceptions.repository_service_exceptions import (
    RepositoryDatabaseError,
    ResourceNotFoundError,
)
from consortium.server.database.repository_database import RepositoryDatabase
from consortium.server.exceptions.infrastructure_exceptions.database_exceptions import (
    BaseDatabaseError,
)
from consortium.server.models.repository_models import RepositoryName
from consortium.server.services.artifacts_service import ArtifactsService
from consortium.server.services.repository_service import RepositoryService
from tests.services_tests.conftest import (
    RecordingEventsService,
    flush_background_tasks,
)

pytestmark = pytest.mark.anyio


@pytest.fixture
def repo_dir(tmp_path: pathlib.Path) -> pathlib.Path:
    d = tmp_path / "artifacts_repo"
    d.mkdir()
    return d


@pytest.fixture
def repo_service(
    repo_dir: pathlib.Path, repository_database: RepositoryDatabase
) -> RepositoryService:
    return RepositoryService(
        repository_directory_path=repo_dir,
        repository_database=repository_database,
        repository_name=RepositoryName.ARTIFACTS,
    )


@pytest.fixture
def events_service() -> RecordingEventsService:
    return RecordingEventsService()


@pytest.fixture
def agents_service() -> MagicMock:
    return MagicMock(spec=["get"])


@pytest.fixture
def service(
    events_service: RecordingEventsService,
    repo_service: RepositoryService,
    agents_service: MagicMock,
) -> ArtifactsService:
    return ArtifactsService(
        events_service=events_service,
        repository_service=repo_service,
        agents_service=agents_service,
    )


async def test_artifact_lifecycle_emits_events_with_full_filename(
    service: ArtifactsService,
    events_service: RecordingEventsService,
):
    reserved_id = service.reserve_id()
    artifact = await service.create_file(
        content="data", name="report.tar.gz", resource_id=reserved_id
    )
    await flush_background_tasks()
    assert str(artifact.resource_id) == str(reserved_id)

    created_events = events_service.events_of_type(EventType.ARTIFACT_CREATED)
    assert len(created_events) == 1
    assert created_events[0].data["name"] == "report.tar.gz"
    assert "extension" not in created_events[0].data

    await service.delete(resource_id=str(reserved_id))
    await flush_background_tasks()
    assert service.get_all() == []
    assert len(events_service.events_of_type(EventType.ARTIFACT_DELETED)) == 1

    with pytest.raises(ResourceNotFoundError):
        service.get(resource_id=str(reserved_id))


async def test_create_artifact_records_agent_attribution(
    service: ArtifactsService,
    agents_service: MagicMock,
):
    anon = await service.create_file(content="anon", name="anon.txt")
    assert anon.data == {"agent": None}
    agents_service.get.assert_not_called()

    agent_id = uuid.uuid4()
    mock_agent = MagicMock(agent_id=agent_id)
    mock_agent.name = "agent-name"
    mock_agent.agent_type = "test_agent_type"
    mock_agent.to_json_reference.return_value = {"agent_id": str(agent_id)}
    agents_service.get.return_value = mock_agent

    owned = await service.create_file(
        content="owned", name="owned.txt", agent_id=agent_id
    )
    assert owned.data == {
        "agent": {
            "agent_id": str(agent_id),
            "name": "agent-name",
            "agent_type": "test_agent_type",
        }
    }
    agents_service.get.assert_called_once_with(agent_id=agent_id)

    serialized = await owned.to_json()
    # A reference to the agent, not the whole of it.
    assert serialized["data"]["resolved_agent"] == {"agent_id": str(agent_id)}


async def test_artifact_filesystem_and_metadata_failures_propagate(
    service: ArtifactsService,
    repository_database: RepositoryDatabase,
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
):
    with pytest.raises(RepositoryResourceFileSystemError):
        await service.add_file(path=tmp_path / "absent.txt")
    with pytest.raises(RepositoryResourceFileSystemError):
        await service.add_directory(path=tmp_path / "absent_dir")

    artifact = await service.create_file(content="x", name="x.txt")

    monkeypatch.setattr(
        repository_database,
        "update",
        AsyncMock(side_effect=BaseDatabaseError(message="injected db failure")),
    )
    with pytest.raises(RepositoryDatabaseError):
        await service.update(
            resource_id=str(artifact.resource_id), description="updated"
        )


async def test_artifact_list_filters_searches_and_sorts_by_its_fields(
    service: ArtifactsService, agents_service: MagicMock
):
    agent = SimpleNamespace(agent_id=uuid.uuid4(), name="agent", agent_type="mock")
    agents_service.get.return_value = agent
    first = await service.create_file(
        content="1", name="zulu", description="first loot", agent_id=agent.agent_id
    )
    second = await service.create_file(
        content="2", name="alpha", description="second loot"
    )
    # The agent is gone, and its artifacts are still found by the ID recorded on them.
    agents_service.reset_mock()

    both = [first.resource_id, second.resource_id]

    def listed(**filters):
        return [item.resource_id for item in service.get_all(**filters)]

    for filters, expected in (
        ({}, both),
        ({"agent_id": str(agent.agent_id).upper()}, both[:1]),
        # Not even the artifact without an agent.
        ({"agent_id": "not-a-uuid"}, []),
        ({"search": "ZUL"}, both[:1]),
        ({"search": "second"}, both[1:]),
        ({"sort": "-datetime_created"}, both[::-1]),
        ({"sort": "name"}, both[::-1]),
        ({"ids": both[1:]}, both[1:]),
        ({"id_prefix": str(both[0])}, both[:1]),
        ({"limit": 1, "offset": 1}, both[1:]),
    ):
        assert listed(**filters) == expected, filters
    agents_service.get.assert_not_called()
