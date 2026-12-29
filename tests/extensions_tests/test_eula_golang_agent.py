import asyncio
import base64
import json
import pathlib
import shutil
import socket
import subprocess
import sys
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from consortium.api.models.enums import TaskState
from consortium.extensions.agents.consortium.eula.golang import (
    agent_generator as golang_generator_module,
)
from consortium.extensions.agents.consortium.eula.golang.agent_generator import (
    build_go_command,
    encode_build_config,
)
from consortium.extensions.agents.consortium.eula.golang.agent_template import (
    AgentTemplate,
)
from consortium.extensions.handlers.consortium.eula.agent_handler import AgentHandler
from consortium.extensions.listeners.consortium.http.listener import Listener
from consortium.framework.framework_exceptions.agent_templates_framework_exceptions import (
    AgentTemplateOptionValueValidationError,
    AgentTemplateValidatingFunctionError,
)
from tests.extension_services_helpers import make_extension_services
from tests.framework_tests.agents_framework_tests.conftest import running_harness

pytestmark = pytest.mark.anyio

_GOLANG_AGENT_SOURCE = (
    pathlib.Path(__file__).resolve().parents[2]
    / "consortium"
    / "extensions"
    / "agents"
    / "consortium"
    / "eula"
    / "golang"
    / "agent_source"
)


@pytest.fixture(scope="session")
def anyio_backend():
    return "asyncio"


def _decode_b64url(encoded: str) -> dict:
    padding = "=" * (-len(encoded) % 4)
    return json.loads(base64.urlsafe_b64decode(encoded + padding).decode("utf-8"))


def _free_local_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.mark.parametrize(
    "bad_parameters",
    [
        {"filename": 123},
        {"filename": ""},
        {"filename": "."},
        {"filename": ".."},
        {"filename": "dir/agent"},
        {"tasks_url_paths": []},
        {"results_url_paths": []},
        {"registration_url_paths": []},
        {"registration_url_paths": ["/reg", "/reg"]},
        {"tasks_url_paths": None},
        {"sleep_time": -1.0},
        {"sleep_time_jitter": -0.1},
    ],
)
def test_golang_agent_template_rejects_invalid_option_values(bad_parameters):
    template = AgentTemplate()
    template._services = make_extension_services()

    with pytest.raises(AgentTemplateOptionValueValidationError):
        template.create_agent_generator(parameters=bad_parameters)


@pytest.mark.parametrize(
    "bad_parameters",
    [
        {"os": "windows", "arch": "mips"},
        {"os": "darwin", "arch": "386"},
        {
            "tasks_url_paths": ["/shared"],
            "results_url_paths": ["/shared"],
            "registration_url_paths": ["/register"],
        },
    ],
)
def test_golang_agent_template_validating_function_rejects_incompatible_options(
    bad_parameters,
):
    template = AgentTemplate()
    template._services = make_extension_services()

    with pytest.raises(AgentTemplateValidatingFunctionError):
        template.create_agent_generator(parameters=bad_parameters)


def test_encode_build_config_produces_ldflags_safe_base64url():
    parameters = {
        "remote_host": "10.0.0.42",
        "remote_port": 8443,
        "sleep_time": 0.25,
        "sleep_time_jitter": 0.1,
        "tasks_url_paths": ["/api/v1/tasks"],
        "results_url_paths": ["/api/v1/results"],
        "registration_url_paths": ["/api/v1/register"],
        "extra_headers": {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0) 'quoted' \"agent\"",
            "X-Note": "café",
        },
    }
    encoded = encode_build_config(parameters)

    # Unpadded base64url has no whitespace, quotes, or '=' that could trip ldflags parsing.
    assert set(encoded) <= set(
        "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
    )
    assert _decode_b64url(encoded) == parameters


async def test_golang_agent_generator_wires_parameters_into_container_build(
    monkeypatch, tmp_path
):
    captured: dict = {}
    exported: list[dict] = []

    async def _fake_runtime_check():
        captured["runtime_checked"] = True

    async def _fake_build_image(context_directory):
        captured["context_directory"] = context_directory
        return "consortium-builder-test"

    async def _fake_build_artifact(
        *, image_tag, command, artifact_path, output_directory, environment
    ):
        captured["image_tag"] = image_tag
        captured["command"] = list(command)
        captured["artifact_path"] = artifact_path
        captured["output_directory"] = output_directory
        captured["environment"] = dict(environment)
        artifact = tmp_path / "built-agent"
        artifact.write_bytes(b"ELF")
        return artifact

    class _PayloadsService:
        async def add_file(self, **kwargs):
            exported.append(kwargs)

    monkeypatch.setattr(
        golang_generator_module,
        "ensure_container_runtime_available",
        _fake_runtime_check,
    )
    monkeypatch.setattr(
        golang_generator_module, "build_container_image", _fake_build_image
    )
    monkeypatch.setattr(
        golang_generator_module, "build_artifact_in_container", _fake_build_artifact
    )

    template = AgentTemplate()
    template._services = make_extension_services(payloads=_PayloadsService())
    generator = template.create_agent_generator(
        parameters={
            "remote_host": "192.0.2.10",
            "remote_port": 8443,
            "tasks_url_paths": ["/api/v1/tasks"],
            "results_url_paths": ["/api/v1/results"],
            "registration_url_paths": ["/api/v1/register"],
            "sleep_time": 0.25,
            "sleep_time_jitter": 0.0,
            "extra_headers": {"User-Agent": "Test Agent", "X-Tag": "café"},
            "filename": "beacon",
            "os": "linux",
            "arch": "arm64",
            "debug": True,
        }
    )

    await generator.start()
    await generator.wait_until_stopped()

    assert captured["runtime_checked"] is True
    assert captured["image_tag"] == "consortium-builder-test"
    assert captured["environment"] == {
        "CGO_ENABLED": "0",
        "GOOS": "linux",
        "GOARCH": "arm64",
    }
    cmd = captured["command"]
    assert cmd[:4] == ["garble", "build", "-tags", "debug"]
    assert "-tiny" not in cmd
    assert "-trimpath" not in cmd
    ldflags_idx = cmd.index("-ldflags")
    ldflags_val = cmd[ldflags_idx + 1]
    assert ldflags_val.startswith("-X eula/config.BuildConfigBase64=")
    decoded = _decode_b64url(ldflags_val.split("=", 1)[1])
    assert decoded == {
        "remote_host": "192.0.2.10",
        "remote_port": 8443,
        "sleep_time": 0.25,
        "sleep_time_jitter": 0.0,
        "tasks_url_paths": ["/api/v1/tasks"],
        "results_url_paths": ["/api/v1/results"],
        "registration_url_paths": ["/api/v1/register"],
        "extra_headers": {"User-Agent": "Test Agent", "X-Tag": "café"},
    }
    assert len(exported) == 1
    assert exported[0]["name"] == "beacon"


def test_build_go_command_aggressively_strips_when_debug_is_false():
    parameters = {
        "remote_host": "127.0.0.1",
        "remote_port": 1337,
        "sleep_time": 1.0,
        "sleep_time_jitter": 0.5,
        "tasks_url_paths": ["/tasks"],
        "results_url_paths": ["/results"],
        "registration_url_paths": ["/register"],
        "extra_headers": {},
        "debug": False,
    }

    garble_cmd = build_go_command(parameters)
    assert garble_cmd[:5] == [
        "garble",
        "-tiny",
        "build",
        "-trimpath",
        "-buildvcs=false",
    ]
    assert "-tags" not in garble_cmd
    ldflags = garble_cmd[garble_cmd.index("-ldflags") + 1]
    assert ldflags.startswith("-s -w -buildid= -X eula/config.BuildConfigBase64=")

    go_cmd = build_go_command(parameters, compiler="go")
    assert go_cmd[:4] == ["go", "build", "-trimpath", "-buildvcs=false"]
    assert "-tiny" not in go_cmd
    go_ldflags = go_cmd[go_cmd.index("-ldflags") + 1]
    assert go_ldflags.startswith("-s -w -buildid= -X eula/config.BuildConfigBase64=")


@pytest.mark.skipif(shutil.which("go") is None, reason="Go toolchain not installed")
async def test_golang_agent_e2e_with_injected_config_against_http_listener(tmp_path):
    port = _free_local_port()
    parameters = {
        "remote_host": "127.0.0.1",
        "remote_port": port,
        "tasks_url_paths": ["/api/v1/tasks"],
        "results_url_paths": ["/api/v1/results"],
        "registration_url_paths": ["/api/v1/register"],
        "sleep_time": 0.05,
        "sleep_time_jitter": 0.0,
        "extra_headers": {
            "User-Agent": "Consortium E2E 'Go' Agent",
            "X-Consortium-Test": "wired-in",
        },
        "debug": False,
    }

    binary = tmp_path / ("eula_agent.exe" if sys.platform == "win32" else "eula_agent")
    build_cmd = build_go_command(parameters, compiler="go", output_path=str(binary))
    build = subprocess.run(
        build_cmd,
        cwd=str(_GOLANG_AGENT_SOURCE),
        capture_output=True,
        text=True,
        check=False,
    )
    assert build.returncode == 0, build.stderr

    db_dir = tmp_path / "db"
    db_dir.mkdir()

    async with running_harness(tmp_path=db_dir) as harness:
        for cap in AgentHandler.capabilities.values():
            harness.offer(cap)
        harness.agent_handler.agent_type = "eula_multi"

        downloaded_artifacts: list[tuple[str, bytes]] = []

        async def _capture_artifact(path, name, **kwargs):
            downloaded_artifacts.append((name, pathlib.Path(path).read_bytes()))

        artifacts_service = AsyncMock()
        artifacts_service.add_file.side_effect = _capture_artifact

        upload_src = tmp_path / "upload_source.bin"
        upload_src.write_bytes(b"consortium-golang-e2e-payload!" * 128)
        assets_service = MagicMock()
        assets_service.get.return_value = SimpleNamespace(
            name="upload_source.bin",
            is_directory=False,
            path=upload_src,
            size=upload_src.stat().st_size,
        )

        harness.agent_handler._services = make_extension_services(
            artifacts=artifacts_service,
            assets=assets_service,
        )

        listener = Listener(
            parameters={
                "local_host": "127.0.0.1",
                "local_port": port,
                "tasks_url_paths": parameters["tasks_url_paths"],
                "results_url_paths": parameters["results_url_paths"],
                "registration_url_paths": parameters["registration_url_paths"],
                "enable_staging": False,
                "staging_url_path_prefixes": ["/stage"],
            }
        )
        harness.attach_listener(listener)
        await listener.start()

        proc = await asyncio.create_subprocess_exec(
            str(binary),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )

        async def _wait_terminal(task_id: uuid.UUID, timeout: float = 75.0):
            deadline = asyncio.get_running_loop().time() + timeout
            while asyncio.get_running_loop().time() < deadline:
                task = await harness.tasks_service.find(task_id=task_id)
                if task is not None and task.state not in (
                    TaskState.QUEUED,
                    TaskState.RUNNING,
                ):
                    return task
                await asyncio.sleep(0.02)
            raise TimeoutError(f"Task {task_id} did not finish within {timeout}s")

        async def _run_task(cmd: str, args: dict | None = None):
            agent = harness.agents_service.get_all()[-1]
            task = await harness.agents_service.task(
                agent_id=agent.agent_id,
                command=cmd,
                arguments=args or {},
            )
            done = await _wait_terminal(task.task_id)
            page = await harness.tasks_service.get_event_log_page(task_id=task.task_id)
            return done, page.entries

        try:
            await harness.wait_for_agent(count=1)

            t, _ = await _run_task("pwd")
            assert t.state == TaskState.SUCCEEDED

            sample = tmp_path / "sample.txt"
            sample.write_text("wired-in e2e check", encoding="utf-8")

            t, entries = await _run_task("cat", {"path": str(sample)})
            assert t.state == TaskState.SUCCEEDED
            assert any("wired-in e2e check" in e.message for e in entries)

            multiline = tmp_path / "lines.txt"
            multiline.write_text(
                "alpha\nbeta\ngamma\ndelta\n", encoding="utf-8", newline="\n"
            )

            t, entries = await _run_task("head", {"path": str(multiline), "lines": 2})
            assert t.state == TaskState.SUCCEEDED
            assert any("alpha\nbeta\n" == e.message for e in entries)

            t, entries = await _run_task("tail", {"path": str(multiline), "lines": 2})
            assert t.state == TaskState.SUCCEEDED
            assert any("gamma\ndelta\n" == e.message for e in entries)

            t, entries = await _run_task(
                "find", {"paths": [str(tmp_path)], "name": "*.txt", "type": "f"}
            )
            assert t.state == TaskState.SUCCEEDED
            assert any(str(multiline) in e.message for e in entries)

            t, entries = await _run_task(
                "grep",
                {
                    "pattern": "GAMMA",
                    "paths": [str(tmp_path)],
                    "recursive": True,
                    "ignore_case": True,
                    "line_number": True,
                    "include": ["*.txt"],
                },
            )
            assert t.state == TaskState.SUCCEEDED
            assert any(f"{multiline}:3:gamma" in e.message for e in entries)

            t, _ = await _run_task("ls", {"path": str(tmp_path)})
            assert t.state == TaskState.SUCCEEDED

            copied = tmp_path / "copied.txt"
            t, _ = await _run_task(
                "cp", {"source": str(sample), "destination": str(copied)}
            )
            assert t.state == TaskState.SUCCEEDED
            assert copied.read_text(encoding="utf-8") == "wired-in e2e check"

            moved = tmp_path / "moved.txt"
            t, _ = await _run_task(
                "mv", {"source": str(copied), "destination": str(moved)}
            )
            assert t.state == TaskState.SUCCEEDED
            assert moved.exists() and not copied.exists()

            t, _ = await _run_task("rm", {"path": str(moved)})
            assert t.state == TaskState.SUCCEEDED
            assert not moved.exists()

            t, _ = await _run_task("cd", {"path": str(tmp_path)})
            assert t.state == TaskState.SUCCEEDED

            # PowerShell can take over 10 seconds to start on a busy Windows CI machine.
            t, entries = await _run_task(
                "shell", {"command": "echo e2e_ok", "timeout": 60}
            )
            assert t.state == TaskState.SUCCEEDED
            assert any("e2e_ok" in e.message for e in entries)

            t, _ = await _run_task("ps")
            assert t.state == TaskState.SUCCEEDED

            t, _ = await _run_task("delay", {"duration": 0.05, "jitter": 0.0})
            assert t.state == TaskState.SUCCEEDED

            t, _ = await _run_task("sleep", {"duration": 0.02})
            assert t.state == TaskState.SUCCEEDED

            t, _ = await _run_task("ping", {"iterations": 2, "timeout": 5.0})
            assert t.state == TaskState.SUCCEEDED

            t, _ = await _run_task("download", {"source": str(sample)})
            assert t.state == TaskState.SUCCEEDED
            assert downloaded_artifacts == [("sample.txt", b"wired-in e2e check")]

            uploaded_dest = tmp_path / "uploaded.bin"
            t, _ = await _run_task(
                "upload",
                {"source_asset": "asset-1", "destination": str(uploaded_dest)},
            )
            assert t.state == TaskState.SUCCEEDED
            assert uploaded_dest.read_bytes() == upload_src.read_bytes()

            before_count = len(harness.agents_service.get_all())
            t, _ = await _run_task("disconnect")
            assert t.state == TaskState.SUCCEEDED
            await harness.wait_for_agent(count=before_count + 1)

            t, _ = await _run_task("kill")
            assert t.state == TaskState.SUCCEEDED
            rc = await asyncio.wait_for(proc.wait(), timeout=5.0)
            assert rc == 0
        finally:
            if proc.returncode is None:
                proc.kill()
                await proc.wait()
            await listener.stop()


@pytest.mark.skipif(shutil.which("go") is None, reason="Go toolchain not installed")
async def test_golang_conditional_compile_build_tags_and_e2e_subset(tmp_path):
    from consortium.extensions.agents.consortium.eula.golang.agent_generator import (
        ALL_CAPABILITIES,
    )
    from consortium.framework.object_exceptions.agent_object_exceptions import (
        AgentCapabilityNotSupportedError,
    )

    enabled = {"pwd", "cat", "kill"}
    cap_map = {cap: (cap in enabled) for cap in ALL_CAPABILITIES}
    port = _free_local_port()
    parameters = {
        "remote_host": "127.0.0.1",
        "remote_port": port,
        "tasks_url_paths": ["/tasks"],
        "results_url_paths": ["/results"],
        "registration_url_paths": ["/register"],
        "sleep_time": 0.05,
        "sleep_time_jitter": 0.0,
        "extra_headers": {},
        "debug": False,
        "capabilities": cap_map,
    }

    binary = tmp_path / (
        "eula_subset.exe" if sys.platform == "win32" else "eula_subset"
    )
    build_cmd = build_go_command(parameters, compiler="go", output_path=str(binary))
    tags_arg = build_cmd[build_cmd.index("-tags") + 1].split(",")
    assert "no_shell" in tags_arg
    assert "no_ps" in tags_arg
    assert "no_pwd" not in tags_arg
    assert "no_cat" not in tags_arg
    assert "no_kill" not in tags_arg

    build = subprocess.run(
        build_cmd,
        cwd=str(_GOLANG_AGENT_SOURCE),
        capture_output=True,
        text=True,
        check=False,
    )
    assert build.returncode == 0, build.stderr

    db_dir = tmp_path / "db"
    db_dir.mkdir()
    async with running_harness(tmp_path=db_dir) as harness:
        for cap in AgentHandler.capabilities.values():
            harness.offer(cap)
        harness.agent_handler.agent_type = "eula_multi"

        listener = Listener(
            parameters={
                "local_host": "127.0.0.1",
                "local_port": port,
                "tasks_url_paths": parameters["tasks_url_paths"],
                "results_url_paths": parameters["results_url_paths"],
                "registration_url_paths": parameters["registration_url_paths"],
                "enable_staging": False,
                "staging_url_path_prefixes": ["/stage"],
            }
        )
        async with harness.running_listener(listener):
            proc = await asyncio.create_subprocess_exec(
                str(binary),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            try:
                agent = await harness.wait_for_agent(count=1)
                assert agent.supported_capabilities == frozenset(enabled)

                # Tasking a disabled capability is denied server-side.
                with pytest.raises(AgentCapabilityNotSupportedError):
                    await harness.agents_service.task(
                        agent_id=agent.agent_id,
                        command="shell",
                        arguments={"command": "echo nope"},
                    )

                # Tasking a compiled-in capability succeeds.
                task = await harness.agents_service.task(
                    agent_id=agent.agent_id,
                    command="pwd",
                    arguments={},
                )
                done = await harness.wait_for_terminal(task_id=task.task_id)
                assert done.state == TaskState.SUCCEEDED

                kill_task = await harness.agents_service.task(
                    agent_id=agent.agent_id,
                    command="kill",
                    arguments={},
                )
                await harness.wait_for_terminal(task_id=kill_task.task_id)
                assert await asyncio.wait_for(proc.wait(), timeout=5.0) == 0
            finally:
                if proc.returncode is None:
                    proc.kill()
                    await proc.wait()


@pytest.mark.skipif(shutil.which("go") is None, reason="Go toolchain not installed")
async def test_golang_agent_e2e_over_websocket_listener(tmp_path):
    from consortium.extensions.listeners.consortium.ws.listener import (
        Listener as WSListener,
    )

    port = _free_local_port()
    parameters = {
        "transport": "ws",
        "remote_host": "127.0.0.1",
        "remote_port": port,
        "tasks_url_paths": ["/tasks"],
        "results_url_paths": ["/results"],
        "registration_url_paths": ["/register"],
        "ws_url_paths": ["/ws-go"],
        "sleep_time": 0.05,
        "sleep_time_jitter": 0.0,
        "extra_headers": {"User-Agent": "Consortium Go WS E2E"},
        "debug": False,
    }

    binary = tmp_path / ("eula_ws.exe" if sys.platform == "win32" else "eula_ws")
    build_cmd = build_go_command(parameters, compiler="go", output_path=str(binary))
    build = subprocess.run(
        build_cmd,
        cwd=str(_GOLANG_AGENT_SOURCE),
        capture_output=True,
        text=True,
        check=False,
    )
    assert build.returncode == 0, build.stderr

    db_dir = tmp_path / "db"
    db_dir.mkdir()
    async with running_harness(tmp_path=db_dir) as harness:
        for cap in AgentHandler.capabilities.values():
            harness.offer(cap)
        harness.agent_handler.agent_type = "eula_multi"

        downloaded_artifacts: list[tuple[str, bytes]] = []

        async def _capture_artifact(path, name, **kwargs):
            downloaded_artifacts.append((name, pathlib.Path(path).read_bytes()))

        artifacts_service = AsyncMock()
        artifacts_service.add_file.side_effect = _capture_artifact

        upload_src = tmp_path / "ws_go_upload.bin"
        upload_src.write_bytes(b"ws-go-binary-payload!" * 64)
        assets_service = MagicMock()
        assets_service.get.return_value = SimpleNamespace(
            name="ws_go_upload.bin",
            is_directory=False,
            path=upload_src,
            size=upload_src.stat().st_size,
        )
        harness.agent_handler._services = make_extension_services(
            artifacts=artifacts_service,
            assets=assets_service,
        )

        listener = WSListener(
            parameters={
                "local_host": "127.0.0.1",
                "local_port": port,
                "ws_url_paths": ["/ws-go"],
                "heartbeat": 0.0,
                "enable_staging": False,
                "staging_url_path_prefixes": ["/stage"],
            }
        )
        async with harness.running_listener(listener):
            proc = await asyncio.create_subprocess_exec(
                str(binary),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            try:
                agent = await harness.wait_for_agent(count=1)

                async def _run(cmd: str, args: dict | None = None):
                    t = await harness.agents_service.task(
                        agent_id=agent.agent_id,
                        command=cmd,
                        arguments=args or {},
                    )
                    done = await harness.wait_for_terminal(task_id=t.task_id)
                    page = await harness.tasks_service.get_event_log_page(
                        task_id=t.task_id
                    )
                    return done, page.entries

                t, _ = await _run("pwd")
                assert t.state == TaskState.SUCCEEDED

                sample = tmp_path / "ws_go_sample.txt"
                sample.write_text("ws-go-hello\n", encoding="utf-8")
                t, entries = await _run("cat", {"path": str(sample)})
                assert t.state == TaskState.SUCCEEDED
                assert any("ws-go-hello" in e.message for e in entries)

                t, _ = await _run("ping", {"iterations": 2, "timeout": 5.0})
                assert t.state == TaskState.SUCCEEDED

                t, _ = await _run("download", {"source": str(sample)})
                assert t.state == TaskState.SUCCEEDED
                assert downloaded_artifacts == [("ws_go_sample.txt", b"ws-go-hello\n")]

                upload_dest = tmp_path / "ws_go_uploaded.bin"
                t, _ = await _run(
                    "upload",
                    {"source_asset": "asset-1", "destination": str(upload_dest)},
                )
                assert t.state == TaskState.SUCCEEDED
                assert upload_dest.read_bytes() == upload_src.read_bytes()

                before_count = len(harness.agents_service.get_all())
                t, _ = await _run("disconnect", {"duration": 0.0})
                assert t.state == TaskState.SUCCEEDED
                agent = await harness.wait_for_agent(count=before_count + 1)

                t, _ = await _run("kill")
                assert t.state == TaskState.SUCCEEDED
                assert await asyncio.wait_for(proc.wait(), timeout=5.0) == 0
            finally:
                if proc.returncode is None:
                    proc.kill()
                    await proc.wait()
