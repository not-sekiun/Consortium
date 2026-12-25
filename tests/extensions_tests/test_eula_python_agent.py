import asyncio
import os
import pathlib
import subprocess
import sys
from types import SimpleNamespace

import pytest

from consortium.extensions.agents.consortium.eula.python.agent_source import (
    agent as eula_agent,
)
from consortium.extensions.agents.consortium.eula.python.agent_source.agent import (
    cp_capability,
    kill_capability,
    rm_capability,
)
from consortium.extensions.handlers.consortium.eula.agent_capabilities.cp import (
    CpCapability,
)
from consortium.extensions.handlers.consortium.eula.agent_capabilities.kill import (
    KillCapability,
)
from consortium.extensions.handlers.consortium.eula.agent_capabilities.rm import (
    RmCapability,
)
from consortium.framework.agents.agent_message_models import (
    Payload,
    TaskOutputMessageModel,
)
from consortium.server.objects.task_objects import TaskState
from tests.framework_tests.agents_framework_tests.conftest import AgentHarness

pytestmark = pytest.mark.anyio


@pytest.fixture(scope="session")
def anyio_backend():
    return "asyncio"


async def _run_capability(capability_cls, agent_fn, **arguments):
    harness = AgentHarness()
    harness.offer(capability_cls)
    agent = harness.register_agent()
    task = await agent.submit_task(command=capability_cls.name, arguments=arguments)
    launch = await agent.get_next_task_message_by_task_id(
        task_id=task.task_id, timeout=5
    )

    messages = []
    connection = SimpleNamespace(
        post_task_message_to_listener=lambda task_id, success, message="", data=None, payload=None: (
            messages.append((success, message, data or {}, payload))
        )
    )
    agent_fn(
        SimpleNamespace(
            task_id=str(task.task_id),
            command=launch.command,
            arguments=launch.arguments,
            data=launch.data,
            connection=connection,
        )
    )
    for success, message, data, payload in messages:
        if task.status.state != TaskState.RUNNING:
            break
        await agent.dispatch_task_output_message(
            task_output_message=TaskOutputMessageModel(
                task_id=task.task_id,
                success=success,
                message=message,
                data=data,
                payload=None if payload is None else Payload.from_bytes(payload),
            )
        )
    async with asyncio.timeout(5):
        while task.status.state == TaskState.RUNNING:
            await asyncio.sleep(0.01)
    return task


async def test_cp_recursive_overwrite_refuses_overlapping_directories_without_data_loss(
    tmp_path,
):
    parent = tmp_path / "parent"
    child = parent / "child"
    child.mkdir(parents=True)
    important = child / "data.txt"
    important.write_bytes(b"keep me")

    # Same directory
    task_same = await _run_capability(
        CpCapability,
        cp_capability,
        source=str(child),
        destination=str(child),
        recursive=True,
        overwrite=True,
    )
    assert task_same.status.state == TaskState.FAILED
    assert important.read_bytes() == b"keep me"

    # Destination is an ancestor of source
    task_ancestor = await _run_capability(
        CpCapability,
        cp_capability,
        source=str(child),
        destination=str(parent),
        recursive=True,
        overwrite=True,
    )
    assert task_ancestor.status.state == TaskState.FAILED
    assert important.read_bytes() == b"keep me"

    # Destination is a descendant of source
    task_descendant = await _run_capability(
        CpCapability,
        cp_capability,
        source=str(parent),
        destination=str(child / "sub"),
        recursive=True,
        overwrite=True,
    )
    assert task_descendant.status.state == TaskState.FAILED
    assert important.read_bytes() == b"keep me"


async def test_cp_recursive_overwrite_replaces_existing_file(tmp_path):
    src_dir = tmp_path / "src"
    src_dir.mkdir()
    (src_dir / "note.txt").write_bytes(b"from dir")
    dest_file = tmp_path / "dest"
    dest_file.write_bytes(b"old file")

    task = await _run_capability(
        CpCapability,
        cp_capability,
        source=str(src_dir),
        destination=str(dest_file),
        recursive=True,
        overwrite=True,
    )

    assert task.status.state == TaskState.SUCCEEDED, task.status
    assert dest_file.is_dir()
    assert (dest_file / "note.txt").read_bytes() == b"from dir"


async def test_cp_same_file_overwrite_reports_failure(tmp_path):
    file_path = tmp_path / "same.txt"
    file_path.write_bytes(b"content")

    task = await _run_capability(
        CpCapability,
        cp_capability,
        source=str(file_path),
        destination=str(file_path),
        overwrite=True,
    )

    assert task.status.state == TaskState.FAILED
    assert file_path.read_bytes() == b"content"


@pytest.mark.parametrize("recursive", [False, True])
async def test_rm_removes_symlink_to_directory_without_touching_target(
    tmp_path, recursive
):
    target = tmp_path / "target"
    target.mkdir()
    target_file = target / "keep.txt"
    target_file.write_bytes(b"intact")
    link = tmp_path / "dir_link"

    try:
        os.symlink(target, link, target_is_directory=True)
    except OSError:
        if sys.platform != "win32":
            raise
        # Windows requires elevated privilege for symlinks; fall back to an NTFS
        # directory junction, which exercises the same non-destructive link removal.
        subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(target)],
            check=True,
            capture_output=True,
        )

    task = await _run_capability(
        RmCapability,
        rm_capability,
        path=str(link),
        recursive=recursive,
    )

    assert task.status.state == TaskState.SUCCEEDED, task.status
    assert not link.exists() and not link.is_symlink()
    assert target_file.read_bytes() == b"intact"


async def test_kill_exits_cleanly_without_site_module_and_completes_task():
    # Verify kill_capability exits cleanly under `python -S` where site's `exit()`
    # builtin is absent (matching frozen PyInstaller executables).
    agent_dir = str(pathlib.Path(eula_agent.__file__).parent)
    result = subprocess.run(
        [
            sys.executable,
            "-S",
            "-c",
            (
                f"import sys; sys.path.insert(0, {agent_dir!r}); "
                "from types import SimpleNamespace; "
                "import agent; "
                "sent = []; "
                "conn = SimpleNamespace(post_task_message_to_listener=lambda **kw: sent.append(kw)); "
                "agent.kill_capability(SimpleNamespace(task_id='t1', connection=conn))"
            ),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr

    # Verify the handler and agent cooperate when kill_capability raises SystemExit.
    def _run_kill(context):
        with pytest.raises(SystemExit) as exc_info:
            kill_capability(context)
        assert exc_info.value.code == 0

    task = await _run_capability(KillCapability, _run_kill)
    assert task.status.state == TaskState.SUCCEEDED, task.status
