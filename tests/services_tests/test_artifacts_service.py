import pathlib
import uuid
from unittest.mock import MagicMock

import pytest

from consortium.framework.event_hooks import EventType
from consortium.server.exceptions.object_exceptions.repository_object_exceptions import (
    RepositoryResourceFileSystemError,
)
from consortium.server.exceptions.service_exceptions.repository_service_exceptions import (
    RepositoryMetadataFileSystemError,
    ResourceNotFoundError,
)
from consortium.server.services.agents_service import AgentsService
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
def repo_service(repo_dir: pathlib.Path) -> RepositoryService:
    return RepositoryService(repository_directory_path=repo_dir)


@pytest.fixture
def events_service() -> RecordingEventsService:
    return RecordingEventsService()


@pytest.fixture
def agents_service() -> MagicMock:
    return MagicMock(spec=AgentsService)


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


async def test_artifact_filesystem_and_metadata_failures_propagate(
    service: ArtifactsService,
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
):
    with pytest.raises(RepositoryResourceFileSystemError):
        await service.add_artifact_file(path=tmp_path / "absent.txt")
    with pytest.raises(RepositoryResourceFileSystemError):
        await service.add_artifact_directory(path=tmp_path / "absent_dir")

    artifact = await service.create_artifact_file(content="x", name="x.txt")

    def raise_oserror(*_args, **_kwargs):
        raise OSError(5, "Input/output error")

    monkeypatch.setattr(pathlib.Path, "open", raise_oserror)
    with pytest.raises(RepositoryMetadataFileSystemError):
        await service.update_artifact_by_resource_id(
            resource_id=str(artifact.resource_id), description="updated"
        )
