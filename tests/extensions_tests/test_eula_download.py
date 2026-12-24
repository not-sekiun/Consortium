import asyncio
import pathlib
import shutil
import zlib
from types import SimpleNamespace

import pytest

from consortium.extensions.agents.consortium.eula.python.agent_source.agent import (
    download_capability,
)
from consortium.extensions.handlers.consortium.eula.agent_capabilities.download import (
    DownloadCapability,
)
from consortium.framework.agents.agent_message_models import (
    Payload,
    TaskOutputMessageModel,
)
from consortium.server.objects.task_objects import TaskState
from tests.extension_services_helpers import make_extension_services
from tests.framework_tests.agents_framework_tests.conftest import AgentHarness

pytestmark = pytest.mark.anyio


@pytest.fixture(scope="session")
def anyio_backend():
    return "asyncio"


class _Artifacts:
    """Keeps what a download hands over before its temporary directory goes away."""

    def __init__(self, directory: pathlib.Path) -> None:
        self.path = directory / "artifact"
        self.name: str | None = None

    async def add_artifact_file(self, path, name, **kwargs) -> None:
        self.name = name
        shutil.copyfile(path, self.path)

    async def add_artifact_directory(self, path, name, **kwargs) -> None:
        self.name = name
        shutil.copytree(path, self.path)


class _Download:
    """Runs the server's side of a download with the messages of an agent."""

    def __init__(self, tmp_path: pathlib.Path) -> None:
        self.harness = AgentHarness()
        self.artifacts = _Artifacts(directory=tmp_path)
        self.harness.agent_handler._services = make_extension_services(
            artifacts_service=self.artifacts
        )
        self.harness.offer(DownloadCapability)
        self.agent = self.harness.register_agent()

    async def run(self, agent_side, **arguments):
        task = await self.agent.submit_task(command="download", arguments=arguments)
        launch = await self.agent.get_next_task_message_by_task_id(
            task_id=task.task_id, timeout=5
        )
        for data, payload in agent_side(launch.arguments):
            if task.status.state != TaskState.RUNNING:
                break
            await self.agent.dispatch_task_output_message(
                task_output_message=TaskOutputMessageModel(
                    task_id=task.task_id,
                    success=True,
                    data=data,
                    payload=None if payload is None else Payload.from_bytes(payload),
                )
            )
        async with asyncio.timeout(5):
            while task.status.state == TaskState.RUNNING:
                await asyncio.sleep(0.01)
        return task


@pytest.fixture
async def download(tmp_path):
    return _Download(tmp_path=tmp_path)


# The messages the bundled Python agent sends for a download.
def _python_agent(arguments):
    messages = []
    connection = SimpleNamespace(
        post_task_message_to_listener=lambda task_id, success, data, payload=None: (
            messages.append((data, payload))
        )
    )
    download_capability(
        SimpleNamespace(task_id=None, arguments=arguments, connection=connection)
    )
    return messages


def _tree(directory: pathlib.Path) -> dict[str, bytes | None]:
    return {
        path.relative_to(directory).as_posix(): (
            path.read_bytes() if path.is_file() else None
        )
        for path in directory.rglob("*")
    }


# The agent's working directory is unrelated to what it is asked to download.
@pytest.mark.parametrize("working_directory", ["", "docs", "elsewhere/deeper"])
async def test_a_directory_arrives_with_its_subdirectories(
    download, tmp_path, monkeypatch, working_directory
):
    target = tmp_path / "target"
    docs = target / "docs"
    (docs / "sub" / "empty").mkdir(parents=True)
    (docs / "top.txt").write_bytes(b"top")
    (docs / "sub" / "nested.txt").write_bytes(b"nested" * 1000)
    (target / "elsewhere" / "deeper").mkdir(parents=True)
    monkeypatch.chdir(target / working_directory)

    task = await download.run(
        _python_agent, source=str(docs), recursive=True, chunk_size=1000
    )

    assert task.status.state == TaskState.SUCCEEDED, task.status
    assert download.artifacts.name == "docs"
    assert _tree(download.artifacts.path) == _tree(docs)


# Level 0 does not compress.
@pytest.mark.parametrize("compression_level", [0, 9])
async def test_a_file_arrives_under_its_own_name(download, tmp_path, compression_level):
    source = tmp_path / "notes.txt"
    source.write_bytes(b"notes")

    task = await download.run(
        _python_agent, source=str(source), compression_level=compression_level
    )

    assert task.status.state == TaskState.SUCCEEDED, task.status
    assert download.artifacts.name == "notes.txt"
    assert download.artifacts.path.read_bytes() == b"notes"


@pytest.mark.parametrize("header_type", ["file", "directory"])
@pytest.mark.parametrize("message_type", ["file", "directory"])
@pytest.mark.parametrize("absolute", [True, False])
async def test_an_agent_cannot_write_outside_the_download(
    download, tmp_path, header_type, message_type, absolute
):
    outside = tmp_path / "server"
    outside.mkdir()
    victim = outside / "server.py"
    victim.write_bytes(b"original")
    target = victim if message_type == "file" else outside / "new"
    # Enough `..` to reach the root from any temporary directory.
    path = (
        str(target)
        if absolute
        else "../" * 40 + target.relative_to(target.anchor).as_posix()
    )

    task = await download.run(
        lambda arguments: [
            ({"type": header_type, "path": "docs"}, None),
            ({"type": message_type, "path": path}, None),
            ({"type": "chunk"}, zlib.compress(b"appended")),
            ({"type": "end_of_transfer"}, None),
        ],
        source="docs",
    )

    assert task.status.state == TaskState.FAILED
    assert _tree(outside) == {"server.py": b"original"}
    assert not download.artifacts.path.exists()


async def test_the_name_of_a_download_does_not_choose_where_it_is_written(download):
    task = await download.run(
        lambda arguments: [
            ({"type": "directory", "path": "docs/.."}, None),
            ({"type": "file", "path": "notes.txt"}, None),
            ({"type": "end_of_transfer"}, None),
        ],
        source="docs",
    )

    assert task.status.state == TaskState.SUCCEEDED, task.status
    # Not the parent of the directory the download was written to.
    assert _tree(download.artifacts.path) == {"notes.txt": b""}


async def test_a_chunk_cannot_expand_beyond_the_chunk_size(download):
    task = await download.run(
        lambda arguments: [
            ({"type": "file", "path": "bomb"}, None),
            ({"type": "chunk"}, zlib.compress(b"0" * 1001)),
            ({"type": "end_of_transfer"}, None),
        ],
        source="bomb",
        chunk_size=1000,
    )

    assert task.status.state == TaskState.FAILED
    assert not download.artifacts.path.exists()
