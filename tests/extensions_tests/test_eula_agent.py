import asyncio
import importlib.util
import pathlib
import urllib.error
import zlib
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from consortium.api.models.enums import TaskState
from consortium.extensions.handlers.consortium.eula.agent_capabilities.download import (
    DownloadCapability,
)
from consortium.extensions.handlers.consortium.eula.agent_capabilities.ping import (
    PingCapability,
)
from consortium.extensions.handlers.consortium.eula.agent_capabilities.upload import (
    UploadCapability,
)
from consortium.framework.agents.agent_message_models import (
    TaskInputMessageModel,
    TaskLaunchMessageModel,
    TaskOutputMessageModel,
)
from tests.extension_services_helpers import make_extension_services
from tests.framework_tests.agents_framework_tests.conftest import (
    AgentHarness,
    running_harness,
)

pytestmark = pytest.mark.anyio

_EULA_AGENT_PATH = (
    pathlib.Path(__file__).resolve().parents[2]
    / "consortium"
    / "extensions"
    / "agents"
    / "consortium"
    / "eula"
    / "python"
    / "agent_source"
    / "agent.py"
)


def _load_eula_agent_module():
    spec = importlib.util.spec_from_file_location("eula_python_agent", _EULA_AGENT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _StopAgentLoop(BaseException):
    """Sentinel BaseException used to exit Agent.run_agent() cleanly in tests."""


class _ScriptedConnection:
    """In-memory stand-in for EULA's Connection driving real agent methods."""

    def __init__(self, eula_mod, incoming_messages):
        self._eula = eula_mod
        self._incoming = list(incoming_messages)
        self.registrations = 0
        self.posted = []
        self.sleep_time = 0.0
        self.sleep_time_jitter = 0.0

    def register_with_listener(self, agent_data):
        self.registrations += 1
        return "test-agent-id"

    def _get_task_message_from_listener(self):
        if not self._incoming:
            raise _StopAgentLoop
        item = self._incoming.pop(0)
        if callable(item):
            return item()
        return item

    def get_task_launch_message_from_listener(self):
        return self._eula.Connection.get_task_launch_message_from_listener(self)

    def get_task_input_message_from_listener(self, expected_task_id=None):
        return self._eula.Connection.get_task_input_message_from_listener(
            self, expected_task_id=expected_task_id
        )

    def post_task_message_to_listener(
        self, task_id, success, message="", data=None, payload=None
    ):
        self.posted.append(
            {
                "task_id": task_id,
                "success": success,
                "message": message,
                "data": {} if data is None else data,
                "payload": payload,
            }
        )


@pytest.fixture
async def eula_harness(tmp_path: pathlib.Path):
    async with running_harness(tmp_path=tmp_path) as harness:
        harness.agent_handler._services = make_extension_services(
            assets_service=MagicMock(),
            artifacts_service=AsyncMock(),
        )
        yield harness


async def _next_outbox_message(harness: AgentHarness, agent):
    message = await harness.outboxes(agent).get_next_task_message_sequential(timeout=1)
    assert message is not None
    return message


# --- EULA Python agent unit tests ---


def test_eula_python_agent_compiles_with_debug_lines_stripped():
    source = _EULA_AGENT_PATH.read_text(encoding="utf-8")
    stripped = "\n".join(
        line for line in source.splitlines() if not line.rstrip().endswith("# DEBUG")
    )
    compile(stripped, str(_EULA_AGENT_PATH), "exec")


def test_get_task_launch_message_ignores_stray_input_messages():
    eula = _load_eula_agent_module()
    launch = eula.TaskLaunchMessage("t2", "pwd", {}, {}, None)
    conn = _ScriptedConnection(
        eula,
        [
            eula.TaskInputMessage("t1", {"type": "chunk"}, b"abc"),
            launch,
        ],
    )

    assert conn.get_task_launch_message_from_listener() is launch


def test_get_task_input_message_preempts_on_launch_and_ignores_wrong_task_id():
    eula = _load_eula_agent_module()
    next_launch = eula.TaskLaunchMessage("t2", "pwd", {}, {}, None)
    conn = _ScriptedConnection(
        eula,
        [
            eula.TaskInputMessage("other-task", {"type": "chunk"}, b"x"),
            next_launch,
        ],
    )

    with pytest.raises(eula.TaskPreemptedError) as exc_info:
        conn.get_task_input_message_from_listener(expected_task_id="t1")

    assert exc_info.value.task_launch_message is next_launch


def test_upload_preemption_closes_file_handle_and_runs_next_task(tmp_path):
    eula = _load_eula_agent_module()
    dest = tmp_path / "partial.bin"
    upload_launch = eula.TaskLaunchMessage(
        "t-upload",
        "upload",
        {"destination": str(dest), "expand": False, "overwrite": True},
        {},
        None,
    )
    pwd_launch = eula.TaskLaunchMessage("t-pwd", "pwd", {}, {}, None)
    conn = _ScriptedConnection(
        eula,
        [
            upload_launch,
            eula.TaskInputMessage(
                "t-upload", {"type": "file", "path": "partial.bin"}, None
            ),
            eula.TaskInputMessage(
                "t-upload", {"type": "chunk"}, zlib.compress(b"hello")
            ),
            pwd_launch,
        ],
    )
    agent = eula.Agent(connection=conn, module_loader=eula.ModuleLoader())

    with pytest.raises(_StopAgentLoop):
        agent.run_agent()

    # The agent did not crash or re-register, ran pwd immediately, and closed dest so it
    # can be unlinked on Windows.
    assert conn.registrations == 1
    assert any(p["task_id"] == "t-pwd" and p["success"] is True for p in conn.posted)
    assert dest.read_bytes() == b"hello"
    dest.unlink()


def test_upload_abort_and_corrupt_chunk_recovery(tmp_path):
    eula = _load_eula_agent_module()

    # Server-initiated abort closes the open handle cleanly without posting a conflict.
    aborted_dest = tmp_path / "aborted.bin"
    abort_launch = eula.TaskLaunchMessage(
        "t-abort",
        "upload",
        {"destination": str(aborted_dest), "expand": False, "overwrite": True},
        {},
        None,
    )
    abort_conn = _ScriptedConnection(
        eula,
        [
            eula.TaskInputMessage(
                "t-abort", {"type": "file", "path": "aborted.bin"}, None
            ),
            eula.TaskInputMessage("t-abort", {"type": "abort"}, None),
        ],
    )
    eula.upload_capability(eula.CapabilityContext(abort_launch, abort_conn))
    assert len(abort_conn.posted) == 1  # only the initial ready ack
    aborted_dest.unlink()

    # Corrupt zlib chunk reports failure and closes the open file handle.
    corrupt_dest = tmp_path / "corrupt.bin"
    corrupt_launch = eula.TaskLaunchMessage(
        "t-corrupt",
        "upload",
        {"destination": str(corrupt_dest), "expand": False, "overwrite": True},
        {},
        None,
    )
    corrupt_conn = _ScriptedConnection(
        eula,
        [
            eula.TaskInputMessage(
                "t-corrupt", {"type": "file", "path": "corrupt.bin"}, None
            ),
            eula.TaskInputMessage("t-corrupt", {"type": "chunk"}, b"not-valid-zlib"),
        ],
    )
    eula.upload_capability(eula.CapabilityContext(corrupt_launch, corrupt_conn))
    assert corrupt_conn.posted[-1]["success"] is False
    corrupt_dest.unlink()


def test_upload_windowed_ack_sends_ack_per_window(tmp_path):
    eula = _load_eula_agent_module()
    dest = tmp_path / "windowed.bin"
    launch = eula.TaskLaunchMessage(
        "t-ul-ack",
        "upload",
        {
            "destination": str(dest),
            "expand": False,
            "overwrite": True,
            "ack_window": 2,
        },
        {},
        None,
    )
    conn = _ScriptedConnection(
        eula,
        [
            eula.TaskInputMessage("t-ul-ack", {"type": "file", "path": "w.bin"}, None),
            *[
                eula.TaskInputMessage(
                    "t-ul-ack", {"type": "chunk"}, zlib.compress(bytes([b]))
                )
                for b in b"ABCDE"
            ],
            eula.TaskInputMessage("t-ul-ack", {"type": "end_of_file"}, None),
            eula.TaskInputMessage("t-ul-ack", {"type": "end_of_transfer"}, None),
        ],
    )

    eula.upload_capability(eula.CapabilityContext(launch, conn))

    ack_posts = [p for p in conn.posted if p["data"].get("type") == "ack"]
    assert len(ack_posts) == 2
    assert all(p["success"] is True for p in conn.posted)
    assert len(conn.posted) == 4  # ready + 2 ACKs + final confirmation
    assert dest.read_bytes() == b"ABCDE"


def test_ping_preemption_and_error_recovery():
    eula = _load_eula_agent_module()
    ping_launch = eula.TaskLaunchMessage("t-ping", "ping", {"iterations": 3}, {}, None)
    pwd_launch = eula.TaskLaunchMessage("t-pwd", "pwd", {}, {}, None)
    conn = _ScriptedConnection(
        eula,
        [
            ping_launch,
            eula.TaskInputMessage("t-ping", {"sequence": 0}, None),
            pwd_launch,
        ],
    )
    agent = eula.Agent(connection=conn, module_loader=eula.ModuleLoader())

    with pytest.raises(_StopAgentLoop):
        agent.run_agent()

    assert conn.registrations == 1
    assert any(p["task_id"] == "t-pwd" and p["success"] is True for p in conn.posted)

    # Missing sequence reports failure instead of raising KeyError.
    malformed_conn = _ScriptedConnection(
        eula,
        [eula.TaskInputMessage("t-ping", {}, None)],
    )
    eula.ping_capability(eula.CapabilityContext(ping_launch, malformed_conn))
    assert malformed_conn.posted[-1]["success"] is False

    # HTTP 401 propagates (so agent re-registers), whereas HTTP 500 is skipped.
    class _FailingPostConnection(_ScriptedConnection):
        def __init__(self, eula_mod, incoming_messages, status_code):
            super().__init__(eula_mod, incoming_messages)
            self._status_code = status_code
            self._posts = 0

        def post_task_message_to_listener(
            self, task_id, success, message="", data=None, payload=None
        ):
            self._posts += 1
            if self._posts == 2:
                raise urllib.error.HTTPError(
                    url="http://127.0.0.1/results",
                    code=self._status_code,
                    msg="err",
                    hdrs=None,
                    fp=None,
                )
            super().post_task_message_to_listener(
                task_id=task_id,
                success=success,
                message=message,
                data=data,
                payload=payload,
            )

    ping_one = eula.TaskLaunchMessage("t-ping", "ping", {"iterations": 1}, {}, None)
    conn_500 = _FailingPostConnection(
        eula, [eula.TaskInputMessage("t-ping", {"sequence": 0}, None)], status_code=500
    )
    eula.ping_capability(eula.CapabilityContext(ping_one, conn_500))

    conn_401 = _FailingPostConnection(
        eula, [eula.TaskInputMessage("t-ping", {"sequence": 0}, None)], status_code=401
    )
    with pytest.raises(urllib.error.HTTPError) as exc_info:
        eula.ping_capability(eula.CapabilityContext(ping_one, conn_401))
    assert exc_info.value.code == 401


def test_download_windowed_ack_abort_and_preemption(tmp_path):
    eula = _load_eula_agent_module()
    source = tmp_path / "payload.bin"
    source.write_bytes(b"ABCDE")

    def _download_launch(task_id: str):
        return eula.TaskLaunchMessage(
            task_id,
            "download",
            {
                "source": str(source),
                "recursive": False,
                "chunk_size": 1,
                "ignore_empty_dirs": False,
                "compression_level": 5,
                "expand": False,
                "ack_window": 2,
            },
            {},
            None,
        )

    # Full transfer: 5 chunks with ack_window=2 consumes 2 ACKs and finishes cleanly.
    ok_conn = _ScriptedConnection(
        eula,
        [
            eula.TaskInputMessage("t-dl-1", {"type": "ack"}, None),
            eula.TaskInputMessage("t-dl-1", {"type": "ack"}, None),
        ],
    )
    eula.download_capability(
        eula.CapabilityContext(_download_launch("t-dl-1"), ok_conn)
    )
    chunk_posts = [p for p in ok_conn.posted if p["data"].get("type") == "chunk"]
    assert len(chunk_posts) == 5
    assert ok_conn.posted[-1]["data"]["type"] == "end_of_transfer"

    # Server abort at first ACK window halts upload immediately after 2 chunks.
    abort_conn = _ScriptedConnection(
        eula,
        [eula.TaskInputMessage("t-dl-2", {"type": "abort"}, None)],
    )
    eula.download_capability(
        eula.CapabilityContext(_download_launch("t-dl-2"), abort_conn)
    )
    assert len([p for p in abort_conn.posted if p["data"].get("type") == "chunk"]) == 2
    assert abort_conn.posted[-1]["data"]["type"] != "end_of_transfer"

    # Preemption at first ACK window stops pushing and runs the next task immediately.
    pwd_launch = eula.TaskLaunchMessage("t-pwd", "pwd", {}, {}, None)
    preempt_conn = _ScriptedConnection(
        eula,
        [_download_launch("t-dl-3"), pwd_launch],
    )
    agent = eula.Agent(connection=preempt_conn, module_loader=eula.ModuleLoader())
    with pytest.raises(_StopAgentLoop):
        agent.run_agent()
    assert preempt_conn.registrations == 1
    assert (
        len([p for p in preempt_conn.posted if p["data"].get("type") == "chunk"]) == 2
    )
    assert any(
        p["task_id"] == "t-pwd" and p["success"] is True for p in preempt_conn.posted
    )


# --- Server-side EULA capability integration tests ---


async def test_download_capability_sends_windowed_acks_and_saves_artifact(eula_harness):
    eula_harness.offer(DownloadCapability)
    agent = eula_harness.register_agent()
    saved_bytes = []

    async def _capture_artifact(path, name, **kwargs):
        saved_bytes.append((name, pathlib.Path(path).read_bytes()))

    eula_harness.agent_handler.services.artifacts_service.add_artifact_file.side_effect = _capture_artifact

    task = await eula_harness.agents_service.task_agent_by_agent_id(
        agent_id=agent.agent_id,
        command="download",
        arguments={"source": "sample.bin", "chunk_size": 4 * 1024 * 1024},
    )
    launch = await _next_outbox_message(eula_harness, agent)
    assert isinstance(launch, TaskLaunchMessageModel)
    ack_window = launch.arguments["ack_window"]
    assert ack_window == 2

    total_chunks = ack_window * 2 + 1
    content = bytes(range(total_chunks))

    await eula_harness.agents_service.dispatch_task_output_message(
        agent_id=agent.agent_id,
        task_output_message=TaskOutputMessageModel(
            task_id=task.task_id,
            success=True,
            data={"type": "file", "path": "sample.bin", "size": len(content)},
        ),
    )

    acks_received = 0
    for idx, byte in enumerate(content, start=1):
        await eula_harness.agents_service.dispatch_task_output_message(
            agent_id=agent.agent_id,
            task_output_message=TaskOutputMessageModel(
                task_id=task.task_id,
                success=True,
                data={"type": "chunk"},
                payload=zlib.compress(bytes([byte])),
            ),
        )
        if idx % ack_window == 0:
            ack = await _next_outbox_message(eula_harness, agent)
            assert isinstance(ack, TaskInputMessageModel)
            assert ack.data == {"type": "ack"}
            acks_received += 1

    await eula_harness.agents_service.dispatch_task_output_message(
        agent_id=agent.agent_id,
        task_output_message=TaskOutputMessageModel(
            task_id=task.task_id, success=True, data={"type": "end_of_file"}
        ),
    )
    await eula_harness.agents_service.dispatch_task_output_message(
        agent_id=agent.agent_id,
        task_output_message=TaskOutputMessageModel(
            task_id=task.task_id, success=True, data={"type": "end_of_transfer"}
        ),
    )

    completed = await eula_harness.wait_for_terminal(task.task_id)
    assert completed.state == TaskState.SUCCEEDED
    assert acks_received == 2
    assert saved_bytes == [("sample.bin", content)]


async def test_download_ack_window_scales_with_chunk_size(eula_harness):
    eula_harness.offer(DownloadCapability)
    agent = eula_harness.register_agent()

    windows = {}
    for chunk_size in (8 * 1024 * 1024, 1024 * 1024, 1024):
        task = await eula_harness.agents_service.task_agent_by_agent_id(
            agent_id=agent.agent_id,
            command="download",
            arguments={"source": "sample.bin", "chunk_size": chunk_size},
        )
        launch = await _next_outbox_message(eula_harness, agent)
        assert isinstance(launch, TaskLaunchMessageModel)
        windows[chunk_size] = launch.arguments["ack_window"]
        await eula_harness.agents_service.dispatch_task_output_message(
            agent_id=agent.agent_id,
            task_output_message=TaskOutputMessageModel(
                task_id=task.task_id, success=False, message="done"
            ),
        )
        await eula_harness.wait_for_terminal(task.task_id)

    assert windows[8 * 1024 * 1024] == 1
    assert windows[8 * 1024 * 1024] < windows[1024 * 1024] < windows[1024]
    assert windows[1024] <= 64


@pytest.mark.parametrize(
    "bad_payload",
    [b"not-valid-zlib", None],
    ids=["corrupt-zlib", "missing-payload"],
)
async def test_download_capability_sends_abort_and_fails_on_bad_chunk(
    eula_harness, bad_payload
):
    eula_harness.offer(DownloadCapability)
    agent = eula_harness.register_agent()
    task = await eula_harness.agents_service.task_agent_by_agent_id(
        agent_id=agent.agent_id,
        command="download",
        arguments={"source": "bad.bin"},
    )
    await _next_outbox_message(eula_harness, agent)

    await eula_harness.agents_service.dispatch_task_output_message(
        agent_id=agent.agent_id,
        task_output_message=TaskOutputMessageModel(
            task_id=task.task_id,
            success=True,
            data={"type": "file", "path": "bad.bin", "size": 10},
        ),
    )
    await eula_harness.agents_service.dispatch_task_output_message(
        agent_id=agent.agent_id,
        task_output_message=TaskOutputMessageModel(
            task_id=task.task_id,
            success=True,
            data={"type": "chunk"},
            payload=bad_payload,
        ),
    )

    abort_msg = await _next_outbox_message(eula_harness, agent)
    assert isinstance(abort_msg, TaskInputMessageModel)
    assert abort_msg.data == {"type": "abort"}
    completed = await eula_harness.wait_for_terminal(task.task_id)
    assert completed.state == TaskState.FAILED


async def test_upload_capability_reports_agent_failure_and_aborts_on_read_error(
    eula_harness, tmp_path
):
    eula_harness.offer(UploadCapability)
    agent = eula_harness.register_agent()
    asset_file = tmp_path / "asset.bin"
    asset_file.write_bytes(b"hello world")
    asset = SimpleNamespace(
        name="asset.bin",
        is_directory=False,
        path=asset_file,
        size=asset_file.stat().st_size,
    )
    eula_harness.agent_handler.services.assets_service.get_asset_by_resource_id.return_value = asset

    # Agent fails on final confirmation -> task must end FAILED, not SUCCEEDED.
    task = await eula_harness.agents_service.task_agent_by_agent_id(
        agent_id=agent.agent_id,
        command="upload",
        arguments={"source_asset": "asset-1", "destination": "/tmp/asset.bin"},
    )
    await _next_outbox_message(eula_harness, agent)
    await eula_harness.agents_service.dispatch_task_output_message(
        agent_id=agent.agent_id,
        task_output_message=TaskOutputMessageModel(task_id=task.task_id, success=True),
    )
    # Drain upload messages until end_of_transfer and verify single-file header is sent once.
    upload_types = []
    while True:
        msg = await _next_outbox_message(eula_harness, agent)
        msg_type = msg.data.get("type")
        upload_types.append(msg_type)
        if msg_type == "end_of_transfer":
            break
    assert upload_types.count("file") == 1

    await eula_harness.agents_service.dispatch_task_output_message(
        agent_id=agent.agent_id,
        task_output_message=TaskOutputMessageModel(
            task_id=task.task_id,
            success=False,
            message="Permission denied writing to '/tmp/asset.bin'",
        ),
    )
    failed = await eula_harness.wait_for_terminal(task.task_id)
    assert failed.state == TaskState.FAILED

    # Server-side OSError reading asset sends an abort input message and ends FAILED.
    missing_asset = SimpleNamespace(
        name="missing.bin",
        is_directory=False,
        path=tmp_path / "does-not-exist.bin",
        size=10,
    )
    eula_harness.agent_handler.services.assets_service.get_asset_by_resource_id.return_value = missing_asset
    task2 = await eula_harness.agents_service.task_agent_by_agent_id(
        agent_id=agent.agent_id,
        command="upload",
        arguments={"source_asset": "asset-2", "destination": "/tmp/missing.bin"},
    )
    await _next_outbox_message(eula_harness, agent)
    await eula_harness.agents_service.dispatch_task_output_message(
        agent_id=agent.agent_id,
        task_output_message=TaskOutputMessageModel(task_id=task2.task_id, success=True),
    )
    # Missing file fails before sending a file header, so the first input is abort.
    abort = await _next_outbox_message(eula_harness, agent)
    assert abort.data == {"type": "abort"}
    failed2 = await eula_harness.wait_for_terminal(task2.task_id)
    assert failed2.state == TaskState.FAILED


async def test_upload_capability_waits_for_windowed_acks_and_halts_on_error(
    eula_harness, tmp_path
):
    eula_harness.offer(UploadCapability)
    agent = eula_harness.register_agent()
    chunk_size = 4 * 1024 * 1024
    # 2 full chunks + 1 trailing byte -> ack_window=2 pauses after chunk 2.
    asset_file = tmp_path / "windowed.bin"
    asset_file.write_bytes(b"\x00" * (chunk_size * 2) + b"!")
    asset = SimpleNamespace(
        name="windowed.bin",
        is_directory=False,
        path=asset_file,
        size=asset_file.stat().st_size,
    )
    eula_harness.agent_handler.services.assets_service.get_asset_by_resource_id.return_value = asset

    # Happy path: chunk 3 is withheld until the agent acknowledges chunks 1-2.
    task = await eula_harness.agents_service.task_agent_by_agent_id(
        agent_id=agent.agent_id,
        command="upload",
        arguments={
            "source_asset": "asset-w1",
            "destination": "/tmp/windowed.bin",
            "chunk_size": chunk_size,
        },
    )
    launch = await _next_outbox_message(eula_harness, agent)
    assert isinstance(launch, TaskLaunchMessageModel)
    assert launch.arguments["ack_window"] == 2
    await eula_harness.agents_service.dispatch_task_output_message(
        agent_id=agent.agent_id,
        task_output_message=TaskOutputMessageModel(task_id=task.task_id, success=True),
    )

    header = await _next_outbox_message(eula_harness, agent)
    chunk1 = await _next_outbox_message(eula_harness, agent)
    chunk2 = await _next_outbox_message(eula_harness, agent)
    assert [header.data["type"], chunk1.data["type"], chunk2.data["type"]] == [
        "file",
        "chunk",
        "chunk",
    ]
    # Server must wait for the window ACK before sending chunk 3.
    paused = await eula_harness.outboxes(agent).get_next_task_message_sequential(
        timeout=0.05
    )
    assert paused is None

    await eula_harness.agents_service.dispatch_task_output_message(
        agent_id=agent.agent_id,
        task_output_message=TaskOutputMessageModel(
            task_id=task.task_id, success=True, data={"type": "ack"}
        ),
    )
    chunk3 = await _next_outbox_message(eula_harness, agent)
    eof = await _next_outbox_message(eula_harness, agent)
    eot = await _next_outbox_message(eula_harness, agent)
    assert [chunk3.data["type"], eof.data["type"], eot.data["type"]] == [
        "chunk",
        "end_of_file",
        "end_of_transfer",
    ]
    await eula_harness.agents_service.dispatch_task_output_message(
        agent_id=agent.agent_id,
        task_output_message=TaskOutputMessageModel(task_id=task.task_id, success=True),
    )
    assert (await eula_harness.wait_for_terminal(task.task_id)).state == (
        TaskState.SUCCEEDED
    )

    # Error at window boundary halts transfer without sending chunk 3.
    task_err = await eula_harness.agents_service.task_agent_by_agent_id(
        agent_id=agent.agent_id,
        command="upload",
        arguments={
            "source_asset": "asset-w2",
            "destination": "/tmp/windowed.bin",
            "chunk_size": chunk_size,
        },
    )
    await _next_outbox_message(eula_harness, agent)
    await eula_harness.agents_service.dispatch_task_output_message(
        agent_id=agent.agent_id,
        task_output_message=TaskOutputMessageModel(
            task_id=task_err.task_id, success=True
        ),
    )
    for _ in range(3):  # file header + 2 chunks
        await _next_outbox_message(eula_harness, agent)
    await eula_harness.agents_service.dispatch_task_output_message(
        agent_id=agent.agent_id,
        task_output_message=TaskOutputMessageModel(
            task_id=task_err.task_id, success=False, message="No space left on device"
        ),
    )
    assert (await eula_harness.wait_for_terminal(task_err.task_id)).state == (
        TaskState.FAILED
    )
    trailing = await eula_harness.outboxes(agent).get_next_task_message_sequential(
        timeout=0
    )
    assert trailing is None


async def test_ping_capability_handles_failed_and_malformed_pongs(
    eula_harness, monkeypatch
):
    eula_harness.offer(PingCapability)
    agent = eula_harness.register_agent()

    # Skip the 1s sleep between iterations so the test runs instantaneously.
    original_sleep = asyncio.sleep

    async def _fast_sleep(delay, *args, **kwargs):
        await original_sleep(0)

    monkeypatch.setattr(
        "consortium.extensions.handlers.consortium.eula.agent_capabilities.ping.asyncio.sleep",
        _fast_sleep,
    )

    # Failure on ready handshake finishes FAILED cleanly.
    task_fail = await eula_harness.agents_service.task_agent_by_agent_id(
        agent_id=agent.agent_id, command="ping", arguments={"iterations": 1}
    )
    await _next_outbox_message(eula_harness, agent)
    await eula_harness.agents_service.dispatch_task_output_message(
        agent_id=agent.agent_id,
        task_output_message=TaskOutputMessageModel(
            task_id=task_fail.task_id, success=False, message="not ready"
        ),
    )
    assert (await eula_harness.wait_for_terminal(task_fail.task_id)).state == (
        TaskState.FAILED
    )

    # Malformed pong missing 'sequence' is discarded without crashing; valid pong wins.
    task_ok = await eula_harness.agents_service.task_agent_by_agent_id(
        agent_id=agent.agent_id,
        command="ping",
        arguments={"iterations": 1, "timeout": 2.0},
    )
    await _next_outbox_message(eula_harness, agent)
    await eula_harness.agents_service.dispatch_task_output_message(
        agent_id=agent.agent_id,
        task_output_message=TaskOutputMessageModel(
            task_id=task_ok.task_id, success=True
        ),
    )
    ping_msg = await _next_outbox_message(eula_harness, agent)
    assert ping_msg.data == {"sequence": 0}
    await eula_harness.agents_service.dispatch_task_output_message(
        agent_id=agent.agent_id,
        task_output_message=TaskOutputMessageModel(
            task_id=task_ok.task_id, success=True, data={}
        ),
    )
    await eula_harness.agents_service.dispatch_task_output_message(
        agent_id=agent.agent_id,
        task_output_message=TaskOutputMessageModel(
            task_id=task_ok.task_id, success=True, data={"sequence": 0}
        ),
    )
    assert (await eula_harness.wait_for_terminal(task_ok.task_id)).state == (
        TaskState.SUCCEEDED
    )

    # Agent reporting failure mid-ping finishes FAILED cleanly (no KeyError).
    task_mid_fail = await eula_harness.agents_service.task_agent_by_agent_id(
        agent_id=agent.agent_id,
        command="ping",
        arguments={"iterations": 1, "timeout": 2.0},
    )
    await _next_outbox_message(eula_harness, agent)
    await eula_harness.agents_service.dispatch_task_output_message(
        agent_id=agent.agent_id,
        task_output_message=TaskOutputMessageModel(
            task_id=task_mid_fail.task_id, success=True
        ),
    )
    await _next_outbox_message(eula_harness, agent)
    await eula_harness.agents_service.dispatch_task_output_message(
        agent_id=agent.agent_id,
        task_output_message=TaskOutputMessageModel(
            task_id=task_mid_fail.task_id,
            success=False,
            message="Received ping input without a sequence number.",
        ),
    )
    assert (await eula_harness.wait_for_terminal(task_mid_fail.task_id)).state == (
        TaskState.FAILED
    )
