import pathlib
import uuid
from unittest.mock import AsyncMock, MagicMock

import pytest

from consortium.framework.event_hooks import EventType
from consortium.server.database.repository_database import RepositoryDatabase
from consortium.server.exceptions.infrastructure_exceptions.database_exceptions import (
    BaseDatabaseError,
)
from consortium.server.exceptions.object_exceptions.repository_object_exceptions import (
    RepositoryResourceFileSystemError,
)
from consortium.server.exceptions.service_exceptions.repository_service_exceptions import (
    RepositoryDatabaseError,
    ResourceNotFoundError,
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
    return MagicMock(spec=["get_agent_by_agent_id"])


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
    reserved_id = service.reserve_resource_id()
    artifact = await service.create_artifact_file(
        content="data", name="report.tar.gz", resource_id=reserved_id
    )
    await flush_background_tasks()
    assert str(artifact.resource_id) == str(reserved_id)

    created_events = events_service.events_of_type(EventType.ARTIFACT_CREATED)
    assert len(created_events) == 1
    assert created_events[0].data["name"] == "report.tar.gz"
    assert "extension" not in created_events[0].data

    await service.delete_artifact_by_resource_id(resource_id=str(reserved_id))
    await flush_background_tasks()
    assert service.get_all_artifacts() == []
    assert len(events_service.events_of_type(EventType.ARTIFACT_DELETED)) == 1

    with pytest.raises(ResourceNotFoundError):
        service.get_artifact_by_resource_id(resource_id=str(reserved_id))


async def test_create_artifact_records_agent_attribution(
    service: ArtifactsService,
    agents_service: MagicMock,
):
    anon = await service.create_artifact_file(content="anon", name="anon.txt")
    assert anon.data == {"agent": None}
    agents_service.get_agent_by_agent_id.assert_not_called()

    agent_id = uuid.uuid4()
    mock_agent = MagicMock(agent_id=agent_id)
    mock_agent.name = "agent-name"
    mock_agent.agent_type.name = "test_agent_type"
    mock_agent.to_json.return_value = {"agent_id": str(agent_id), "name": "agent-name"}
    agents_service.get_agent_by_agent_id.return_value = mock_agent

    owned = await service.create_artifact_file(
        content="owned", name="owned.txt", agent_id=agent_id
    )
    assert owned.data == {
        "agent": {
            "agent_id": str(agent_id),
            "name": "agent-name",
            "agent_type": "test_agent_type",
        }
    }
    agents_service.get_agent_by_agent_id.assert_called_once_with(agent_id=agent_id)

    serialized = await owned.to_json()
    assert serialized["data"]["resolved_agent"] == {
        "agent_id": str(agent_id),
        "name": "agent-name",
    }


async def test_artifact_filesystem_and_metadata_failures_propagate(
    service: ArtifactsService,
    repository_database: RepositoryDatabase,
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
):
    with pytest.raises(RepositoryResourceFileSystemError):
        await service.add_artifact_file(path=tmp_path / "absent.txt")
    with pytest.raises(RepositoryResourceFileSystemError):
        await service.add_artifact_directory(path=tmp_path / "absent_dir")

    artifact = await service.create_artifact_file(content="x", name="x.txt")

    monkeypatch.setattr(
        repository_database,
        "update_resource_by_resource_id",
        AsyncMock(side_effect=BaseDatabaseError(message="injected db failure")),
    )
    with pytest.raises(RepositoryDatabaseError):
        await service.update_artifact_by_resource_id(
            resource_id=str(artifact.resource_id), description="updated"
        )
