import uuid
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from consortium.framework.service_exceptions.repository_service_exceptions import (
    ResourceNotFoundError,
)
from consortium.server.database.repository_database import RepositoryDatabase
from consortium.server.models.repository_models import RepositoryName
from consortium.server.services.agent_file_manager_service import (
    AgentFileManagerService,
)
from consortium.server.services.artifacts_service import ArtifactsService
from consortium.server.services.assets_service import AssetsService
from consortium.server.services.repository_service import RepositoryService
from tests.archive_helpers import zip_bytes
from tests.services_tests.conftest import RecordingEventsService

pytestmark = pytest.mark.anyio

# The file manager an agent is given, over real assets and artifacts services sharing
# one repository. Only the agents service, which looks up the owning agent to attribute
# artifacts to it, is a stand-in.


@pytest.fixture
def agent():
    return SimpleNamespace(
        agent_id=uuid.uuid4(),
        name="agent-name",
        agent_type="test_agent_type",
    )


@pytest.fixture
def services(tmp_path, agent, repository_database: RepositoryDatabase):
    repository_directory = tmp_path / "repository"
    repository_directory.mkdir()
    repository = RepositoryService(
        repository_directory_path=repository_directory,
        repository_database=repository_database,
        repository_name=RepositoryName.ARTIFACTS,
    )
    events = RecordingEventsService()
    agents_service = MagicMock(spec=["get"])
    agents_service.get.return_value = agent
    assets = AssetsService(
        events_service=events,
        repository_service=repository,
        user_accounts_service=MagicMock(spec=["get"]),
    )
    artifacts = ArtifactsService(
        events_service=events,
        repository_service=repository,
        agents_service=agents_service,
    )
    return SimpleNamespace(
        assets=assets,
        artifacts=artifacts,
        file_manager=AgentFileManagerService(
            agent=agent, assets_service=assets, artifacts_service=artifacts
        ),
    )


@pytest.mark.parametrize(
    "create",
    ["create_file", "add_file", "create_directory", "add_directory"],
)
async def test_artifacts_the_agent_creates_are_attributed_to_it(
    services, agent, tmp_path, create
):
    file_manager = services.file_manager
    source = tmp_path / "source"
    if create == "create_file":
        artifact = await file_manager.create_artifact_file(
            content=b"bytes", name="report"
        )
    elif create == "add_file":
        source.write_bytes(b"bytes")
        artifact = await file_manager.add_artifact_file(path=source, copy=True)
    elif create == "create_directory":
        artifact = await file_manager.create_artifact_directory(
            content=zip_bytes({"inner.txt": b"inner"}),
            archive_file_format="zip",
            name="bundle",
        )
    else:
        source.mkdir()
        (source / "inner.txt").write_text("inner", encoding="utf-8")
        artifact = await file_manager.add_artifact_directory(path=source, copy=True)

    assert artifact.data["agent"]["agent_id"] == str(agent.agent_id)
    found = file_manager.get_artifact(artifact_id=artifact.resource_id)
    assert found.resource_id == artifact.resource_id
    assert [a.resource_id for a in file_manager.get_all_artifacts()] == [
        artifact.resource_id
    ]


async def test_the_agent_reads_file_assets_but_not_directories(services):
    file_manager = services.file_manager
    asset = await services.assets.create_file(content=b"asset content")
    directory = await services.assets.create_directory(name="folder")

    found = file_manager.get_asset(asset_id=asset.resource_id)
    assert found.resource_id == asset.resource_id
    assert {a.resource_id for a in file_manager.get_all_assets()} == {
        asset.resource_id,
        directory.resource_id,
    }
    assert file_manager.read_asset(asset_id=asset.resource_id) == ("asset content")
    chunks = file_manager.read_asset(
        asset_id=asset.resource_id, binary=True, chunk_size=5
    )
    assert b"".join(chunks) == b"asset content"
    with pytest.raises(IsADirectoryError):
        file_manager.read_asset(asset_id=directory.resource_id)


# The artifact is created without the file manager, so no agent is recorded on it: the
# agent is not limited to the artifacts it created itself.
async def test_the_agent_reads_updates_and_deletes_any_artifact(services):
    file_manager = services.file_manager
    artifact = await services.artifacts.create_file(
        content=b"artifact content", name="old", description="kept"
    )
    directory = await services.artifacts.create_directory(name="folder")
    artifact_id = artifact.resource_id

    assert file_manager.read_artifact(artifact_id=artifact_id) == "artifact content"
    chunks = file_manager.read_artifact(
        artifact_id=artifact_id, binary=True, chunk_size=5
    )
    assert b"".join(chunks) == b"artifact content"
    with pytest.raises(IsADirectoryError):
        file_manager.read_artifact(artifact_id=directory.resource_id)

    updated = await file_manager.update_artifact(artifact_id=artifact_id, name="new")
    assert (updated.name, updated.description) == ("new", "kept")

    await file_manager.delete_artifact(artifact_id=artifact_id)
    with pytest.raises(ResourceNotFoundError):
        file_manager.get_artifact(artifact_id=artifact_id)


@pytest.mark.parametrize(
    ("method", "source", "owner_filter"),
    [
        ("get_all_assets", "assets", "user_account_id"),
        ("get_all_artifacts", "artifacts", "agent_id"),
    ],
)
def test_lists_are_asked_for_with_the_parameters_given(
    agent, method, source, owner_filter
):
    sources = {"assets": MagicMock(), "artifacts": MagicMock()}
    file_manager = AgentFileManagerService(
        agent=agent,
        assets_service=sources["assets"],
        artifacts_service=sources["artifacts"],
    )
    parameters = {
        owner_filter: uuid.uuid4(),
        "ids": [uuid.uuid4()],
        "id_prefix": "3fa8",
        "search": "loot",
        "sort": "-name",
        "limit": 5,
        "offset": 1,
    }

    result = getattr(file_manager, method)(**parameters)

    assert result is sources[source].get_all.return_value
    sources[source].get_all.assert_called_once_with(**parameters)
