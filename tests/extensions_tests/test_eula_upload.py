import asyncio
import pathlib
import uuid
from types import SimpleNamespace

import pytest

from consortium.extensions.agents.consortium.eula.python.agent_source.agent import (
    TaskInputMessage,
    upload_capability,
)
from consortium.extensions.handlers.consortium.eula.agent_capabilities.upload import (
    UploadCapability,
)
from consortium.framework.agents._task_messages_queue import END_OF_STREAM
from consortium.framework.agents.agent_message_models import (
    TaskOutputMessageModel,
)
from consortium.server.exceptions.service_exceptions.repository_service_exceptions import (
    ResourceNotFoundError,
)
from consortium.server.objects.repository_objects import (
    RepositoryDirectory,
    RepositoryFile,
)
from consortium.server.objects.task_objects import TaskState
from tests.extension_services_helpers import make_extension_services
from tests.framework_tests.agents_framework_tests.conftest import AgentHarness

pytestmark = pytest.mark.anyio


@pytest.fixture(scope="session")
def anyio_backend():
    return "asyncio"


class _AssetsService:
    """In-memory assets store backed by real RepositoryFile/RepositoryDirectory objects."""

    def __init__(self, repo_dir: pathlib.Path) -> None:
        self.repo_dir = repo_dir
        self.repo_dir.mkdir(parents=True, exist_ok=True)
        self._assets: dict[str, RepositoryFile | RepositoryDirectory] = {}

    def add_file(self, name: str, content: bytes) -> RepositoryFile:
        resource_id = uuid.uuid4()
        # Mirrors RepositoryService: on-disk storage uses the UUID, not display name.
        storage_path = self.repo_dir / str(resource_id)
        storage_path.write_bytes(content)
        asset = RepositoryFile(path=storage_path, name=name, resource_id=resource_id)
        self._assets[str(resource_id)] = asset
        return asset

    def add_directory(
        self, name: str, files: dict[str, bytes | None]
    ) -> RepositoryDirectory:
        resource_id = uuid.uuid4()
        storage_path = self.repo_dir / str(resource_id)
        storage_path.mkdir()
        for rel_path, content in files.items():
            target = storage_path / rel_path
            if content is None:
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(content)
        asset = RepositoryDirectory(
            path=storage_path, name=name, resource_id=resource_id
        )
        self._assets[str(resource_id)] = asset
        return asset

    def get_asset_by_resource_id(
        self, resource_id: str | uuid.UUID
    ) -> RepositoryFile | RepositoryDirectory:
        key = str(resource_id)
        if key not in self._assets:
            raise ResourceNotFoundError(resource_id=key, repository_name="assets")
        return self._assets[key]


class _Upload:
    """Runs the server's UploadCapability paired with the bundled Python agent."""

    def __init__(self, tmp_path: pathlib.Path) -> None:
        self.assets = _AssetsService(repo_dir=tmp_path / "repo")
        self.harness = AgentHarness()
        self.harness.agent_handler._services = make_extension_services(
            assets_service=self.assets
        )
        self.harness.offer(UploadCapability)
        self.agent = self.harness.register_agent()

    async def run(self, **arguments):
        task = await self.agent.submit_task(command="upload", arguments=arguments)
        launch = await self.agent.get_next_task_message_by_task_id(
            task_id=task.task_id, timeout=5
        )
        loop = asyncio.get_running_loop()

        def _get_input():
            async def _pull():
                msg = await self.agent.get_next_task_message_by_task_id(
                    task_id=task.task_id, timeout=5
                )
                assert msg is not None and msg is not END_OF_STREAM
                payload = await msg.payload.read() if msg.payload is not None else None
                return TaskInputMessage(
                    task_id=str(msg.task_id), data=msg.data, payload=payload
                )

            return asyncio.run_coroutine_threadsafe(_pull(), loop).result(timeout=5)

        def _post_output(task_id, success, message="", data=None, payload=None):
            async def _push():
                await self.agent.dispatch_task_output_message(
                    task_output_message=TaskOutputMessageModel(
                        task_id=task.task_id,
                        success=success,
                        message=message,
                        data=data or {},
                        payload=payload,
                    )
                )

            asyncio.run_coroutine_threadsafe(_push(), loop).result(timeout=5)

        connection = SimpleNamespace(
            get_task_input_message_from_listener=_get_input,
            post_task_message_to_listener=_post_output,
        )
        context = SimpleNamespace(
            task_id=str(task.task_id),
            arguments=launch.arguments,
            connection=connection,
        )

        await asyncio.to_thread(upload_capability, context)

        async with asyncio.timeout(5):
            while task.status.state == TaskState.RUNNING:
                await asyncio.sleep(0.01)

        # Ensure the agent drained every input message produced for this upload.
        remaining = await self.agent.get_next_task_message_by_task_id(
            task_id=task.task_id, timeout=0
        )
        assert remaining is END_OF_STREAM
        return task


def _tree(directory: pathlib.Path) -> dict[str, bytes | None]:
    return {
        path.relative_to(directory).as_posix(): (
            path.read_bytes() if path.is_file() else None
        )
        for path in directory.rglob("*")
    }


@pytest.fixture
async def upload(tmp_path):
    return _Upload(tmp_path=tmp_path)


async def test_single_file_upload_into_existing_directory_uses_asset_name(
    upload, tmp_path
):
    asset = upload.assets.add_file(name="payload.bin", content=b"hello world" * 200)
    target_dir = tmp_path / "dest_dir"
    target_dir.mkdir()

    task = await upload.run(
        source_asset=str(asset.resource_id),
        destination=str(target_dir),
        overwrite=True,
        chunk_size=500,
    )

    assert task.status.state == TaskState.SUCCEEDED, task.status
    assert (target_dir / "payload.bin").read_bytes() == b"hello world" * 200
    assert not (target_dir / str(asset.resource_id)).exists()


async def test_directory_upload_places_contents_directly_under_destination(
    upload, tmp_path
):
    expected = {
        "top.txt": b"top",
        "sub": None,
        "sub/empty": None,
        "sub/nested.txt": b"nested" * 500,
    }
    asset = upload.assets.add_directory(name="tools", files=expected)
    destination = tmp_path / "target"

    task = await upload.run(
        source_asset=str(asset.resource_id),
        destination=str(destination),
        recursive=True,
        chunk_size=400,
    )

    assert task.status.state == TaskState.SUCCEEDED, task.status
    assert _tree(destination) == expected
    assert not (destination / str(asset.resource_id)).exists()


async def test_agent_write_failure_reports_failed_and_drains_queued_messages(
    upload, tmp_path
):
    asset = upload.assets.add_directory(
        name="bundle",
        files={"a.txt": b"a" * 500, "b.txt": b"b" * 500},
    )
    # Destination is an existing regular file, so os.makedirs fails on the agent.
    blocking_file = tmp_path / "already_a_file"
    blocking_file.write_bytes(b"original")

    task = await upload.run(
        source_asset=str(asset.resource_id),
        destination=str(blocking_file),
        recursive=True,
        overwrite=True,
        chunk_size=100,
    )

    assert task.status.state == TaskState.FAILED
    assert blocking_file.read_bytes() == b"original"


async def test_server_missing_file_aborts_cleanly_without_hanging_agent(
    upload, tmp_path
):
    asset = upload.assets.add_file(name="gone.txt", content=b"temporary")
    # Delete the underlying file on disk after registration to trigger server OSError.
    asset.path.unlink()
    destination = tmp_path / "out.txt"

    task = await upload.run(
        source_asset=str(asset.resource_id),
        destination=str(destination),
    )

    assert task.status.state == TaskState.FAILED
    assert not destination.exists()


async def test_non_recursive_directory_upload_skips_subdirectories(upload, tmp_path):
    asset = upload.assets.add_directory(
        name="tools",
        files={
            "top.txt": b"top",
            "sub": None,
            "sub/nested.txt": b"nested",
        },
    )
    destination = tmp_path / "target"

    task = await upload.run(
        source_asset=str(asset.resource_id),
        destination=str(destination),
        recursive=False,
    )

    assert task.status.state == TaskState.SUCCEEDED, task.status
    assert _tree(destination) == {"top.txt": b"top"}


async def test_ignore_empty_dirs_skips_direct_and_nested_empty_directories(
    upload, tmp_path
):
    asset = upload.assets.add_directory(
        name="tools",
        files={
            "top.txt": b"top",
            "empty": None,
            "nested_empty/inner_empty": None,
            "populated/deep/file.txt": b"data",
        },
    )
    destination = tmp_path / "target"

    task = await upload.run(
        source_asset=str(asset.resource_id),
        destination=str(destination),
        recursive=True,
        ignore_empty_dirs=True,
    )

    assert task.status.state == TaskState.SUCCEEDED, task.status
    assert _tree(destination) == {
        "top.txt": b"top",
        "populated": None,
        "populated/deep": None,
        "populated/deep/file.txt": b"data",
    }
