import pathlib
import shutil
import zlib
from types import SimpleNamespace

import pytest

from consortium.api.models.enums import TaskState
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
from tests.extension_services_helpers import make_extension_services
from tests.framework_tests.agents_framework_tests.conftest import (
    AgentHarness,
    running_harness,
)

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

    def __init__(self, harness: AgentHarness, tmp_path: pathlib.Path) -> None:
        self.harness = harness
        self.artifacts = _Artifacts(directory=tmp_path)
        self.harness.agent_handler._services = make_extension_services(
            artifacts_service=self.artifacts
        )
        self.harness.offer(DownloadCapability)
        self.agent = self.harness.register_agent()

    async def run(self, agent_side, **arguments):
        agent_id = self.agent.agent_id
        agents_service = self.harness.agents_service
        task = await agents_service.task_agent_by_agent_id(
            agent_id=agent_id, command="download", arguments=arguments
        )
        launch = await agents_service.get_next_task_message_by_task_id(
            agent_id=agent_id, task_id=task.task_id, timeout=5
        )
        for item in agent_side(launch.arguments):
            task = await self.harness.tasks_service.get_task_by_task_id(
                task_id=task.task_id
            )
            if task.state != TaskState.RUNNING:
                break
            if len(item) == 2:
                data, payload = item
                success, message = True, ""
            else:
                success, message, data, payload = item
            await agents_service.dispatch_task_output_message(
                agent_id=agent_id,
                task_output_message=TaskOutputMessageModel(
                    task_id=task.task_id,
                    success=success,
                    message=message,
                    data=data,
                    payload=None if payload is None else Payload.from_bytes(payload),
                ),
            )
        return await self.harness.wait_for_terminal(task_id=task.task_id)

    # An agent that sends many chunks waits for a reply, so a refusal has to reach it.
    async def was_aborted(self, task) -> bool:
        message = await self.harness.agents_service.get_next_task_message_by_task_id(
            agent_id=self.agent.agent_id, task_id=task.task_id, timeout=5
        )
        return message.data == {"type": "abort"}


@pytest.fixture
async def download(tmp_path):
    async with running_harness(tmp_path=tmp_path) as harness:
        yield _Download(harness=harness, tmp_path=tmp_path)


# The messages the bundled Python agent sends for a download.
def _python_agent(arguments):
    messages = []
    connection = SimpleNamespace(
        post_task_message_to_listener=lambda task_id, success, message="", data=None, payload=None: (
            messages.append((success, message, data or {}, payload))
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

    assert task.state == TaskState.SUCCEEDED, task.error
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

    assert task.state == TaskState.SUCCEEDED, task.error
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

    assert task.state == TaskState.FAILED
    assert await download.was_aborted(task)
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

    assert task.state == TaskState.SUCCEEDED, task.error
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

    assert task.state == TaskState.FAILED
    assert await download.was_aborted(task)
    assert not download.artifacts.path.exists()


async def test_directory_with_trailing_slash_preserves_directory_name(
    download, tmp_path
):
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "a.txt").write_bytes(b"hello")

    task = await download.run(_python_agent, source=f"{docs}/", recursive=True)

    assert task.state == TaskState.SUCCEEDED, task.error
    assert download.artifacts.name == "docs"
    assert _tree(download.artifacts.path) == {"a.txt": b"hello"}


async def test_agent_aborts_cleanly_on_unreadable_file_without_trailing_messages(
    download, tmp_path, monkeypatch
):
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "a.txt").write_bytes(b"first")
    (docs / "b.txt").write_bytes(b"second")

    real_open = open

    def _deny_first(file, *args, **kwargs):
        if pathlib.Path(file).name == "a.txt":
            raise PermissionError("denied")
        return real_open(file, *args, **kwargs)

    # Windows does not enforce chmod read-denial for the file owner and creating
    # symlinks requires elevated privilege, so intercepting open() is the portable
    # way to trigger a real mid-directory PermissionError.
    monkeypatch.setattr("builtins.open", _deny_first)
    messages = _python_agent(
        {
            "source": str(docs),
            "recursive": True,
            "chunk_size": 1024,
            "ignore_empty_dirs": False,
            "compression_level": 5,
            "expand": False,
        }
    )

    # Should send directory header, then a single failure and stop — no end_of_transfer.
    assert messages[-1][0] is False
    assert all(msg[2].get("type") != "end_of_transfer" for msg in messages)

    task = await download.run(lambda arguments: messages, source=str(docs))
    assert task.state == TaskState.FAILED
    assert not download.artifacts.path.exists()


@pytest.mark.parametrize("reported_size", [1, -5])
async def test_growing_file_or_negative_size_does_not_crash_progress(
    download, reported_size
):
    task = await download.run(
        lambda arguments: [
            ({"type": "file", "path": "growing.log", "size": reported_size}, None),
            ({"type": "chunk"}, zlib.compress(b"0123456789")),
            ({"type": "end_of_file"}, None),
            ({"type": "end_of_transfer"}, None),
        ],
        source="growing.log",
    )

    assert task.state == TaskState.SUCCEEDED, task.error
    assert download.artifacts.path.read_bytes() == b"0123456789"


@pytest.mark.parametrize(
    "messages",
    [
        # Chunk before any file announcement in directory mode
        [
            ({"type": "directory", "path": "docs"}, None),
            ({"type": "chunk"}, zlib.compress(b"data")),
            ({"type": "end_of_transfer"}, None),
        ],
        # Chunk without binary payload
        [
            ({"type": "file", "path": "a.txt", "size": 4}, None),
            ({"type": "chunk"}, None),
            ({"type": "end_of_transfer"}, None),
        ],
        # File targeting directory root itself (".")
        [
            ({"type": "directory", "path": "docs"}, None),
            ({"type": "file", "path": "."}, None),
            ({"type": "chunk"}, zlib.compress(b"data")),
            ({"type": "end_of_transfer"}, None),
        ],
        # File entry sent during single-file download
        [
            ({"type": "file", "path": "single.txt", "size": 4}, None),
            ({"type": "file", "path": "other.txt", "size": 4}, None),
            ({"type": "end_of_transfer"}, None),
        ],
        # Malformed header
        [
            ({"type": "invalid", "path": "docs"}, None),
        ],
    ],
)
async def test_malformed_agent_download_messages_fail_cleanly(download, messages):
    task = await download.run(lambda arguments: messages, source="docs")

    assert task.state == TaskState.FAILED
    assert not download.artifacts.path.exists()


async def test_nested_file_creates_missing_parent_directories(download):
    task = await download.run(
        lambda arguments: [
            ({"type": "directory", "path": "docs"}, None),
            ({"type": "file", "path": "nested/deep/file.txt", "size": 2}, None),
            ({"type": "chunk"}, zlib.compress(b"ok")),
            ({"type": "end_of_file"}, None),
            ({"type": "end_of_transfer"}, None),
        ],
        source="docs",
    )

    assert task.state == TaskState.SUCCEEDED, task.error
    assert _tree(download.artifacts.path) == {
        "nested": None,
        "nested/deep": None,
        "nested/deep/file.txt": b"ok",
    }


async def test_non_recursive_directory_download_skips_subdirectories(
    download, tmp_path
):
    docs = tmp_path / "docs"
    (docs / "sub").mkdir(parents=True)
    (docs / "top.txt").write_bytes(b"top")
    (docs / "sub" / "nested.txt").write_bytes(b"nested")

    task = await download.run(_python_agent, source=str(docs), recursive=False)

    assert task.state == TaskState.SUCCEEDED, task.error
    assert _tree(download.artifacts.path) == {"top.txt": b"top"}


async def test_ignore_empty_dirs_skips_direct_and_nested_empty_directories(
    download, tmp_path
):
    docs = tmp_path / "docs"
    (docs / "empty").mkdir(parents=True)
    (docs / "nested_empty" / "inner_empty").mkdir(parents=True)
    (docs / "populated" / "deep").mkdir(parents=True)
    (docs / "top.txt").write_bytes(b"top")
    (docs / "populated" / "deep" / "file.txt").write_bytes(b"data")

    task = await download.run(
        _python_agent,
        source=str(docs),
        recursive=True,
        ignore_empty_dirs=True,
    )

    assert task.state == TaskState.SUCCEEDED, task.error
    assert _tree(download.artifacts.path) == {
        "top.txt": b"top",
        "populated": None,
        "populated/deep": None,
        "populated/deep/file.txt": b"data",
    }


async def test_name_option_overrides_downloaded_artifact_display_name(
    download, tmp_path
):
    source = tmp_path / "original.txt"
    source.write_bytes(b"hello")

    task = await download.run(
        _python_agent,
        source=str(source),
        name="custom-label.txt",
    )

    assert task.state == TaskState.SUCCEEDED, task.error
    assert download.artifacts.name == "custom-label.txt"
    assert download.artifacts.path.read_bytes() == b"hello"
