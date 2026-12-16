import io
import uuid
import zipfile
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from consortium.server.database.repository_database import RepositoryDatabase
from consortium.server.models.repository_models import RepositoryName
from consortium.server.services.agent_file_manager_service import (
    AgentFileManagerService,
)
from consortium.server.services.artifacts_service import ArtifactsService
from consortium.server.services.assets_service import AssetsService
from consortium.server.services.repository_service import RepositoryService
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
        agent_type=SimpleNamespace(name="test_agent_type"),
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
    agents_service = MagicMock(spec=["get_agent_by_agent_id"])
    agents_service.get_agent_by_agent_id.return_value = agent
    assets = AssetsService(
        events_service=events,
        repository_service=repository,
        user_accounts_service=MagicMock(spec=["get_user_account_by_user_account_id"]),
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


def _zip() -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("inner.txt", "inner")
    return buffer.getvalue()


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
            content=_zip(), archive_file_format="zip", name="bundle"
        )
    else:
        source.mkdir()
        (source / "inner.txt").write_text("inner", encoding="utf-8")
        artifact = await file_manager.add_artifact_directory(path=source, copy=True)

    assert artifact.data["agent"]["agent_id"] == str(agent.agent_id)
    found = file_manager.get_artifact_by_artifact_id(artifact_id=artifact.resource_id)
    assert found.resource_id == artifact.resource_id
    assert [a.resource_id for a in file_manager.get_all_artifacts()] == [
        artifact.resource_id
    ]


async def test_the_agent_reads_file_assets_but_not_directories(services):
    file_manager = services.file_manager
    asset = await services.assets.create_asset_file(content=b"asset content")
    directory = await services.assets.create_asset_directory(name="folder")

    found = file_manager.get_asset_by_asset_id(asset_id=asset.resource_id)
    assert found.resource_id == asset.resource_id
    assert {a.resource_id for a in file_manager.get_all_assets()} == {
        asset.resource_id,
        directory.resource_id,
    }
    assert file_manager.read_asset_by_asset_id(asset_id=asset.resource_id) == (
        "asset content"
    )
    chunks = file_manager.read_asset_by_asset_id(
        asset_id=asset.resource_id, binary=True, chunk_size=5
    )
    assert b"".join(chunks) == b"asset content"
    with pytest.raises(IsADirectoryError):
        file_manager.read_asset_by_asset_id(asset_id=directory.resource_id)
