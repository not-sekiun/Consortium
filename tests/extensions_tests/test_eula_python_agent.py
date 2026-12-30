import http.server
import json
import logging
import os
import pathlib
import socket
import subprocess
import sys
import threading
import urllib.error
from types import SimpleNamespace

import pytest

from consortium.extensions.agents.consortium.eula.python.agent_source import (
    agent as eula_agent,
)
from consortium.extensions.agents.consortium.eula.python.agent_source.agent import (
    Agent,
    Connection,
    ModuleLoader,
    TaskLaunchMessage,
    cat_capability,
    cp_capability,
    find_capability,
    grep_capability,
    head_capability,
    kill_capability,
    open_capability,
    pkill_capability,
    ps_capability,
    rm_capability,
    shell_capability,
    tail_capability,
)
from consortium.extensions.agents.consortium.eula.python.agent_template import (
    AgentTemplate,
)
from consortium.extensions.handlers.consortium.eula.agent_capabilities.cat import (
    CatCapability,
)
from consortium.extensions.handlers.consortium.eula.agent_capabilities.cp import (
    CpCapability,
)
from consortium.extensions.handlers.consortium.eula.agent_capabilities.delay import (
    DelayCapability,
)
from consortium.extensions.handlers.consortium.eula.agent_capabilities.download import (
    DownloadCapability,
)
from consortium.extensions.handlers.consortium.eula.agent_capabilities.find import (
    FindCapability,
)
from consortium.extensions.handlers.consortium.eula.agent_capabilities.grep import (
    GrepCapability,
)
from consortium.extensions.handlers.consortium.eula.agent_capabilities.head import (
    HeadCapability,
)
from consortium.extensions.handlers.consortium.eula.agent_capabilities.kill import (
    KillCapability,
)
from consortium.extensions.handlers.consortium.eula.agent_capabilities.open import (
    OpenCapability,
)
from consortium.extensions.handlers.consortium.eula.agent_capabilities.pkill import (
    PkillCapability,
)
from consortium.extensions.handlers.consortium.eula.agent_capabilities.ps import (
    PsCapability,
)
from consortium.extensions.handlers.consortium.eula.agent_capabilities.rm import (
    RmCapability,
)
from consortium.extensions.handlers.consortium.eula.agent_capabilities.shell import (
    ShellCapability,
)
from consortium.extensions.handlers.consortium.eula.agent_capabilities.tail import (
    TailCapability,
)
from consortium.framework.agents.agent_message_models import (
    Payload,
    TaskOutputMessageModel,
)
from consortium.framework.framework_exceptions.agent_templates_framework_exceptions import (
    AgentTemplateOptionValueValidationError,
)
from consortium.framework.object_exceptions.agent_object_exceptions import (
    AgentCapabilityOptionValueValidationError,
    AgentCapabilityValidatingFunctionError,
)
from consortium.framework.objects.task_objects import TaskState
from tests.extension_services_helpers import make_extension_services
from tests.framework_tests.agents_framework_tests.conftest import running_harness

pytestmark = pytest.mark.anyio


@pytest.fixture(scope="session")
def anyio_backend():
    return "asyncio"


@pytest.fixture
async def harness(tmp_path):
    async with running_harness(tmp_path=tmp_path) as harness:
        yield harness


async def _run_capability(harness, capability_cls, agent_fn, **arguments):
    harness.offer(capability_cls)
    agent = await harness.register_agent()
    task = await harness.agents_service.task(
        agent_id=agent.agent_id, command=capability_cls.name, arguments=arguments
    )
    launch = await harness.agents_service.get_next_task_message(
        agent_id=agent.agent_id, task_id=task.task_id, timeout=5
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
        task = await harness.tasks_service.get(task_id=task.task_id)
        if task.state != TaskState.RUNNING:
            break
        await harness.agents_service.submit_task_message(
            agent_id=agent.agent_id,
            task_output_message=TaskOutputMessageModel(
                task_id=task.task_id,
                success=success,
                message=message,
                data=data,
                payload=None if payload is None else Payload.from_bytes(payload),
            ),
        )
    return await harness.wait_for_terminal(task_id=task.task_id)


async def _events(harness, task):
    page = await harness.tasks_service.get_event_log_page(task_id=task.task_id)
    return page.entries


async def test_cp_recursive_overwrite_refuses_overlapping_directories_without_data_loss(
    harness,
    tmp_path,
):
    parent = tmp_path / "parent"
    child = parent / "child"
    child.mkdir(parents=True)
    important = child / "data.txt"
    important.write_bytes(b"keep me")

    # Same directory
    task_same = await _run_capability(
        harness,
        CpCapability,
        cp_capability,
        source=str(child),
        destination=str(child),
        recursive=True,
        overwrite=True,
    )
    assert task_same.state == TaskState.FAILED
    assert important.read_bytes() == b"keep me"

    # Destination is an ancestor of source
    task_ancestor = await _run_capability(
        harness,
        CpCapability,
        cp_capability,
        source=str(child),
        destination=str(parent),
        recursive=True,
        overwrite=True,
    )
    assert task_ancestor.state == TaskState.FAILED
    assert important.read_bytes() == b"keep me"

    # Destination is a descendant of source
    task_descendant = await _run_capability(
        harness,
        CpCapability,
        cp_capability,
        source=str(parent),
        destination=str(child / "sub"),
        recursive=True,
        overwrite=True,
    )
    assert task_descendant.state == TaskState.FAILED
    assert important.read_bytes() == b"keep me"


async def test_cp_recursive_overwrite_replaces_existing_file(harness, tmp_path):
    src_dir = tmp_path / "src"
    src_dir.mkdir()
    (src_dir / "note.txt").write_bytes(b"from dir")
    dest_file = tmp_path / "dest"
    dest_file.write_bytes(b"old file")

    task = await _run_capability(
        harness,
        CpCapability,
        cp_capability,
        source=str(src_dir),
        destination=str(dest_file),
        recursive=True,
        overwrite=True,
    )

    assert task.state == TaskState.SUCCEEDED, task.error
    assert dest_file.is_dir()
    assert (dest_file / "note.txt").read_bytes() == b"from dir"


async def test_cp_same_file_overwrite_reports_failure(harness, tmp_path):
    file_path = tmp_path / "same.txt"
    file_path.write_bytes(b"content")

    task = await _run_capability(
        harness,
        CpCapability,
        cp_capability,
        source=str(file_path),
        destination=str(file_path),
        overwrite=True,
    )

    assert task.state == TaskState.FAILED
    assert file_path.read_bytes() == b"content"


@pytest.mark.parametrize("recursive", [False, True])
async def test_rm_removes_symlink_to_directory_without_touching_target(
    harness, tmp_path, recursive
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
        harness,
        RmCapability,
        rm_capability,
        path=str(link),
        recursive=recursive,
    )

    assert task.state == TaskState.SUCCEEDED, task.error
    assert not link.exists() and not link.is_symlink()
    assert target_file.read_bytes() == b"intact"


async def test_kill_exits_cleanly_without_site_module_and_completes_task(harness):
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

    task = await _run_capability(harness, KillCapability, _run_kill)
    assert task.state == TaskState.SUCCEEDED, task.error


async def test_cat_and_shell_report_failure_on_broad_os_errors(harness, tmp_path):
    regular_file = tmp_path / "file.txt"
    regular_file.write_text("hello", encoding="utf-8")

    # Traversing through a regular file triggers NotADirectoryError (not in old tuple).
    cat_task = await _run_capability(
        harness,
        CatCapability,
        cat_capability,
        path=str(regular_file / "child"),
    )
    assert cat_task.state == TaskState.FAILED

    # Passing an existing directory as the shell binary triggers PermissionError/OSError.
    shell_task = await _run_capability(
        harness,
        ShellCapability,
        shell_capability,
        command="echo hi",
        shell=str(tmp_path),
    )
    assert shell_task.state == TaskState.FAILED


async def test_cat_reads_utf8_content_across_platforms(harness, tmp_path):
    utf8_text = "café — 日本語 — 🚀"
    utf8_file = tmp_path / "unicode.txt"
    utf8_file.write_text(utf8_text, encoding="utf-8")

    task = await _run_capability(
        harness, CatCapability, cat_capability, path=str(utf8_file)
    )

    assert task.state == TaskState.SUCCEEDED, task.error
    assert any(utf8_text in entry.message for entry in await _events(harness, task))


async def test_shell_runs_compound_cd_command_without_intercepting_it(
    harness, tmp_path
):
    sub = tmp_path / "sub"
    sub.mkdir()
    before_cwd = os.getcwd()
    command = (
        f'cd "{sub}"; echo ran_compound'
        if sys.platform == "win32"
        else f'cd "{sub}" && echo ran_compound'
    )

    task = await _run_capability(
        harness,
        ShellCapability,
        shell_capability,
        command=command,
        # PowerShell can take over 10 seconds to start on a busy Windows CI machine.
        timeout=60,
    )

    assert task.state == TaskState.SUCCEEDED, task.error
    assert os.getcwd() == before_cwd
    assert any(
        "ran_compound" in entry.message for entry in await _events(harness, task)
    )


@pytest.mark.parametrize("bad_timeout", [0, -5])
async def test_shell_rejects_non_positive_timeout(harness, bad_timeout):
    harness.offer(ShellCapability)
    agent = await harness.register_agent()

    with pytest.raises(AgentCapabilityOptionValueValidationError):
        await harness.agents_service.task(
            agent_id=agent.agent_id,
            command="shell",
            arguments={"command": "echo hi", "timeout": bad_timeout},
        )


def test_run_agent_recovers_from_capability_exceptions_and_transient_network_errors():
    class _StopTest(BaseException):
        pass

    registrations = 0
    posted = []
    poll_results = [
        # Transient network blip should NOT trigger re-registration
        urllib.error.URLError("temporary glitch"),
        # Capability raising an unexpected error should post failure and stay registered
        TaskLaunchMessage(
            task_id="task-boom",
            command="boom",
            arguments={},
            data={},
            payload=None,
        ),
        # HTTP 401 indicates invalid/expired registration and SHOULD trigger re-registration
        urllib.error.HTTPError(
            url="http://127.0.0.1/tasks",
            code=401,
            msg="Unauthorized",
            hdrs=None,
            fp=None,
        ),
        _StopTest(),
    ]

    class _FakeConnection:
        sleep_time = 0
        sleep_time_jitter = 0

        def register_with_listener(self, agent_data):
            nonlocal registrations
            registrations += 1
            return f"agent-{registrations}"

        def get_task_launch_message_from_listener(self):
            item = poll_results.pop(0)
            if isinstance(item, BaseException):
                raise item
            return item

        def post_task_message_to_listener(
            self, task_id, success, message="", data=None, payload=None
        ):
            posted.append((task_id, success, message, data))

    agent = Agent(connection=_FakeConnection(), module_loader=ModuleLoader())
    agent.capability_dispatch["boom"] = lambda ctx: (_ for _ in ()).throw(
        RuntimeError("unexpected crash")
    )

    with pytest.raises(_StopTest):
        agent.run_agent()

    # Initial registration + one re-registration after 401 (none for URLError or boom).
    assert registrations == 2
    assert len(posted) == 1
    assert posted[0][0] == "task-boom"
    assert posted[0][1] is False


def test_debug_logging_formats_received_task_and_debug_stripping_compiles():
    # Verify debug-stripped source (the exact logic used when debug=False) is valid syntax.
    source_text = pathlib.Path(eula_agent.__file__).read_text(encoding="utf-8")
    stripped = "\n".join(
        line
        for line in source_text.splitlines()
        if not line.rstrip().endswith("# DEBUG")
    )
    compile(stripped, "agent.py", "exec")

    # Verify logging.debug on GET does not raise a formatting TypeError when debug=True.
    payload_body = json.dumps(
        {
            "task_id": "task-1",
            "command": "pwd",
            "arguments": {},
            "data": {"note": "%s 100%"},
        }
    ).encode("utf-8")

    register_body = json.dumps({"agent_id": "test-agent-id"}).encode("utf-8")

    class _Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            self.rfile.read(length)
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(register_body)))
            self.end_headers()
            self.wfile.write(register_body)

        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload_body)))
            self.end_headers()
            self.wfile.write(payload_body)

        def log_message(self, format, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    errors = []
    formatted = []

    class _CaptureHandler(logging.Handler):
        def emit(self, record):
            try:
                formatted.append(self.format(record))
            except Exception:
                self.handleError(record)

        def handleError(self, record):
            errors.append(record)

    root_logger = logging.getLogger()
    capture = _CaptureHandler(level=logging.DEBUG)
    prev_level = root_logger.level
    root_logger.setLevel(logging.DEBUG)
    root_logger.addHandler(capture)
    try:
        conn = Connection(
            remote_host="127.0.0.1",
            remote_port=port,
            sleep_time=0,
            sleep_time_jitter=0,
            tasks_url_paths=["/tasks"],
            results_url_paths=["/results"],
            registration_url_paths=["/register"],
        )
        conn.register_with_listener(agent_data={})
        msg = conn.get_task_launch_message_from_listener()
        assert msg.command == "pwd"
    finally:
        root_logger.removeHandler(capture)
        root_logger.setLevel(prev_level)
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)

    assert errors == []
    assert any("GET" in line and "pwd" in line for line in formatted)


def test_connection_rotates_task_paths_and_preserves_agent_cookie(monkeypatch):
    seen_paths = []
    seen_cookies = []
    task_body = json.dumps(
        {
            "task_id": "t1",
            "command": "pwd",
            "arguments": {},
            "data": {},
        }
    ).encode("utf-8")
    register_body = json.dumps({"agent_id": "real-agent-id"}).encode("utf-8")

    class _Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            self.rfile.read(length)
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(register_body)))
            self.end_headers()
            self.wfile.write(register_body)

        def do_GET(self):
            seen_paths.append(self.path)
            seen_cookies.append(self.headers.get("Cookie"))
            if len(seen_paths) < 12:
                self.send_response(204)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(task_body)))
            self.end_headers()
            self.wfile.write(task_body)

        def log_message(self, format, *args):
            pass

    monkeypatch.setattr(
        eula_agent,
        "EXTRA_HEADERS",
        {"User-Agent": "test", "Cookie": "decoy-cookie"},
    )
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        conn = Connection(
            remote_host="127.0.0.1",
            remote_port=port,
            sleep_time=0,
            sleep_time_jitter=0,
            tasks_url_paths=["/t1", "/t2", "/t3", "/t4"],
            results_url_paths=["/results"],
            registration_url_paths=["/register"],
        )
        conn.register_with_listener(agent_data={})
        msg = conn.get_task_launch_message_from_listener()
        assert msg.command == "pwd"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)

    assert len(set(seen_paths)) > 1
    assert all(cookie == "real-agent-id" for cookie in seen_cookies)


def test_connection_brackets_ipv6_host_and_rejects_multipart_without_json():
    register_body = json.dumps({"agent_id": "ipv6-agent"}).encode("utf-8")
    boundary = "test-boundary"
    multipart_body = (
        f"--{boundary}\r\n"
        'Content-Disposition: form-data; name="payload"\r\n'
        "Content-Type: application/octet-stream\r\n"
        "\r\n"
        "rawbytes\r\n"
        f"--{boundary}--\r\n"
    ).encode("ascii")

    class _IPv6Server(http.server.ThreadingHTTPServer):
        address_family = socket.AF_INET6

    class _Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            self.rfile.read(length)
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(register_body)))
            self.end_headers()
            self.wfile.write(register_body)

        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", f"multipart/mixed; boundary={boundary}")
            self.send_header("Content-Length", str(len(multipart_body)))
            self.end_headers()
            self.wfile.write(multipart_body)

        def log_message(self, format, *args):
            pass

    server = _IPv6Server(("::1", 0), _Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        conn = Connection(
            remote_host="::1",
            remote_port=port,
            sleep_time=0,
            sleep_time_jitter=0,
            tasks_url_paths=["/tasks"],
            results_url_paths=["/results"],
            registration_url_paths=["/register"],
        )
        assert conn.register_with_listener(agent_data={}) == "ipv6-agent"
        with pytest.raises(ValueError, match="json"):
            conn.get_task_launch_message_from_listener()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


@pytest.mark.parametrize(
    "bad_parameters",
    [
        {"filename": 123},
        {"filename": ""},
        {"filename": ".."},
        {"filename": "dir/agent"},
        {"tasks_url_paths": []},
        {"results_url_paths": []},
        {"registration_url_paths": []},
        {"registration_url_paths": ["/reg", "/reg"]},
        {"tasks_url_paths": None},
        {"sleep_time": -1.0},
    ],
)
def test_agent_template_rejects_invalid_option_values(bad_parameters):
    template = AgentTemplate()
    template._services = make_extension_services()

    with pytest.raises(AgentTemplateOptionValueValidationError):
        template.create_agent_generator(parameters=bad_parameters)


async def test_agent_generator_accepts_nested_url_paths_and_substitutes_in_single_pass():
    created_payloads = []

    class _PayloadsService:
        async def create_file(self, **kwargs):
            created_payloads.append(kwargs)

    template = AgentTemplate()
    template._services = make_extension_services(payloads=_PayloadsService())
    generator = template.create_agent_generator(
        parameters={
            "remote_host": "REMOTE_PORT = 1337",
            "remote_port": 8443,
            "tasks_url_paths": ["/api/v1/tasks"],
            "results_url_paths": ["/api/v1/results"],
            "registration_url_paths": ["/api/v1/register"],
            "extra_headers": {"X-Note": "café"},
            "debug": False,
        }
    )

    await generator.start()
    await generator.wait_until_stopped()

    assert len(created_payloads) == 1
    content = created_payloads[0]["content"]
    compile(content, "agent.py", "exec")
    # Single-pass substitution must not rewrite REMOTE_PORT inside REMOTE_HOST's value.
    assert "REMOTE_HOST = 'REMOTE_PORT = 1337'" in content
    assert "REMOTE_PORT = 8443" in content
    assert "TASKS_URL_PATHS = ['/api/v1/tasks']" in content
    assert "'X-Note': 'café'" in content


async def test_open_capability_reports_success_and_failure(
    harness, tmp_path, monkeypatch
):
    # Test the real OS failure path on Windows; on POSIX xdg-open/open launches async.
    if sys.platform == "win32":
        missing = tmp_path / "does_not_exist.txt"
        failed_task = await _run_capability(
            harness, OpenCapability, open_capability, path=str(missing)
        )
        assert failed_task.state == TaskState.FAILED

    # Intercept the OS GUI launcher so automated tests do not pop open desktop windows.
    launched = []
    if sys.platform == "win32":
        monkeypatch.setattr(os, "startfile", lambda path: launched.append(path))
    else:
        monkeypatch.setattr(
            subprocess,
            "Popen",
            lambda cmd, **kwargs: launched.append(cmd),
        )

    target = tmp_path / "readme.txt"
    target.write_text("hi", encoding="utf-8")
    ok_task = await _run_capability(
        harness, OpenCapability, open_capability, path=str(target)
    )

    assert ok_task.state == TaskState.SUCCEEDED, ok_task.error
    assert len(launched) == 1


async def test_capability_option_nullability_rejects_none_on_concrete_defaults(harness):
    harness.offer(DelayCapability)
    harness.offer(DownloadCapability)
    agent = await harness.register_agent()

    # delay.duration has a concrete default (1.0), so explicit None must be rejected.
    with pytest.raises(AgentCapabilityOptionValueValidationError):
        await harness.agents_service.task(
            agent_id=agent.agent_id, command="delay", arguments={"duration": None}
        )

    # download.name has default_value=None, so explicit None remains valid.
    task = await harness.agents_service.task(
        agent_id=agent.agent_id,
        command="download",
        arguments={"source": "notes.txt", "name": None},
    )
    assert task.arguments["name"] is None


async def test_ps_lists_current_process_and_formats_table(harness):
    task = await _run_capability(harness, PsCapability, ps_capability)

    assert task.state == TaskState.SUCCEEDED, task.error
    events = await _events(harness, task)
    final_event = events[-1]
    processes = final_event.data["processes"]
    assert isinstance(processes, list) and len(processes) > 0
    assert [proc["pid"] for proc in processes] == sorted(
        proc["pid"] for proc in processes
    )

    current_pid = os.getpid()
    current_ppid = os.getppid()
    matching = [proc for proc in processes if proc["pid"] == current_pid]
    assert len(matching) == 1
    assert matching[0]["ppid"] == current_ppid
    assert isinstance(matching[0]["name"], str) and matching[0]["name"]

    assert "pid" in final_event.message
    assert "ppid" in final_event.message
    assert "name" in final_event.message
    assert str(current_pid) in final_event.message


async def test_ps_reports_failure_on_unsupported_platform(harness, monkeypatch):
    monkeypatch.setattr(sys, "platform", "unsupported-os")

    task = await _run_capability(harness, PsCapability, ps_capability)

    assert task.state == TaskState.FAILED


async def test_ps_escapes_rich_markup_in_process_names(harness):
    def _fake_ps_agent(context):
        context.connection.post_task_message_to_listener(
            task_id=context.task_id,
            success=True,
            message="Listed 1 process(es).",
            data={
                "processes": [
                    {"pid": 42, "ppid": 1, "name": "[bold red]proc[/bold red]"}
                ]
            },
        )

    task = await _run_capability(harness, PsCapability, _fake_ps_agent)

    assert task.state == TaskState.SUCCEEDED, task.error
    final_event = (await _events(harness, task))[-1]
    assert "[bold red]proc[/bold red]" in final_event.message

    # Malformed process payload from the agent fails cleanly rather than raising.
    def _malformed_ps_agent(context):
        context.connection.post_task_message_to_listener(
            task_id=context.task_id,
            success=True,
            message="Listed processes.",
            data={"processes": [{"pid": "not-an-int"}]},
        )

    malformed_task = await _run_capability(harness, PsCapability, _malformed_ps_agent)
    assert malformed_task.state == TaskState.FAILED


async def test_ps_filters_by_name_handler_side(harness):
    seen_arguments = []

    def _fake_ps_agent(context):
        seen_arguments.append(dict(context.arguments))
        context.connection.post_task_message_to_listener(
            task_id=context.task_id,
            success=True,
            message="Listed 3 process(es).",
            data={
                "processes": [
                    {"pid": 10, "ppid": 1, "name": "Python.exe"},
                    {"pid": 20, "ppid": 1, "name": "explorer.exe"},
                    {"pid": 30, "ppid": 10, "name": "my_python_worker"},
                ]
            },
        )

    task = await _run_capability(harness, PsCapability, _fake_ps_agent, name="PYTHON")

    assert task.state == TaskState.SUCCEEDED, task.error
    assert seen_arguments == [{}]
    final_event = (await _events(harness, task))[-1]
    assert [proc["pid"] for proc in final_event.data["processes"]] == [10, 30]
    assert "Python.exe" in final_event.message
    assert "my_python_worker" in final_event.message
    assert "explorer.exe" not in final_event.message

    # Empty string filter is rejected by option validation.
    harness.offer(PsCapability)
    agent = await harness.register_agent()
    with pytest.raises(AgentCapabilityOptionValueValidationError):
        await harness.agents_service.task(
            agent_id=agent.agent_id, command="ps", arguments={"name": ""}
        )


@pytest.mark.parametrize("force", [False, True])
async def test_pkill_terminates_multiple_child_processes_by_pids(harness, force):
    children = [
        subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(60)"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        for _ in range(2)
    ]
    try:
        pids = [child.pid for child in children]
        task = await _run_capability(
            harness,
            PkillCapability,
            pkill_capability,
            pids=pids,
            force=force,
        )
        assert task.state == TaskState.SUCCEEDED, task.error
        final_event = (await _events(harness, task))[-1]
        assert final_event.data["killed"] == pids
        assert final_event.data["failed"] == []
        for child in children:
            assert child.wait(timeout=5) != 0
    finally:
        for child in children:
            if child.poll() is None:
                child.kill()
                child.wait(timeout=5)


async def test_pkill_unions_pids_and_name_deduplicating_and_excluding_self(
    harness, monkeypatch
):
    children = [
        subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(60)"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        for _ in range(3)
    ]
    try:
        pid_only, pid_overlap, name_only = [child.pid for child in children]

        # Scope the process list to the spawned test children plus our own PID so
        # name matching cannot touch unrelated host or xdist worker processes.
        monkeypatch.setattr(
            eula_agent,
            "_list_processes",
            lambda: [
                {"pid": os.getpid(), "ppid": os.getppid(), "name": "target_worker.exe"},
                {"pid": pid_overlap, "ppid": os.getpid(), "name": "Target_Worker.exe"},
                {"pid": name_only, "ppid": os.getpid(), "name": "my_target_worker"},
                {"pid": 99999999, "ppid": 1, "name": "unrelated.exe"},
            ],
        )

        task = await _run_capability(
            harness,
            PkillCapability,
            pkill_capability,
            pids=[pid_only, pid_overlap],
            name="TARGET_WORKER",
        )
        assert task.state == TaskState.SUCCEEDED, task.error
        final_event = (await _events(harness, task))[-1]
        assert final_event.data["killed"] == [pid_only, pid_overlap, name_only]
        assert final_event.data["failed"] == []
        for child in children:
            assert child.wait(timeout=5) != 0
    finally:
        for child in children:
            if child.poll() is None:
                child.kill()
                child.wait(timeout=5)


async def test_pkill_by_name_fails_when_no_processes_match(harness, monkeypatch):
    monkeypatch.setattr(
        eula_agent,
        "_list_processes",
        lambda: [{"pid": os.getpid(), "ppid": os.getppid(), "name": "only_self"}],
    )

    task = await _run_capability(
        harness,
        PkillCapability,
        pkill_capability,
        name="only_self",
    )
    assert task.state == TaskState.FAILED


@pytest.mark.parametrize("bad_pid", [0, -1])
async def test_pkill_rejects_invalid_options(harness, bad_pid):
    harness.offer(PkillCapability)
    agent = await harness.register_agent()

    with pytest.raises(AgentCapabilityOptionValueValidationError):
        await harness.agents_service.task(
            agent_id=agent.agent_id, command="pkill", arguments={"pids": [bad_pid]}
        )

    with pytest.raises(AgentCapabilityOptionValueValidationError):
        await harness.agents_service.task(
            agent_id=agent.agent_id, command="pkill", arguments={"name": ""}
        )

    with pytest.raises(AgentCapabilityValidatingFunctionError):
        await harness.agents_service.task(
            agent_id=agent.agent_id, command="pkill", arguments={}
        )


async def test_pkill_reports_partial_and_total_failures_for_bad_pids(harness):
    child = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        # Mix a real PID with a nonexistent PID and an out-of-range Windows PID:
        # the valid child is still terminated, and the task reports partial failure.
        nonexistent_pid = 2**30 + 1
        overflow_pid = 2**40
        partial_task = await _run_capability(
            harness,
            PkillCapability,
            pkill_capability,
            pids=[child.pid, nonexistent_pid, overflow_pid],
        )
        assert partial_task.state == TaskState.FAILED
        assert child.wait(timeout=5) != 0
        final_event = (await _events(harness, partial_task))[-1]
        assert final_event.data["killed"] == [child.pid]
        assert [entry["pid"] for entry in final_event.data["failed"]] == [
            nonexistent_pid,
            overflow_pid,
        ]
    finally:
        if child.poll() is None:
            child.kill()
            child.wait(timeout=5)

    # Agent-side guards refuse non-positive PIDs or missing targets if reached directly.
    messages = []
    connection = SimpleNamespace(
        post_task_message_to_listener=lambda **kwargs: messages.append(kwargs)
    )
    pkill_capability(
        SimpleNamespace(
            task_id="t-bad-pid",
            command="pkill",
            arguments={"pids": [0], "name": None, "force": False},
            data={},
            connection=connection,
        )
    )
    pkill_capability(
        SimpleNamespace(
            task_id="t-empty",
            command="pkill",
            arguments={"pids": [], "name": None, "force": False},
            data={},
            connection=connection,
        )
    )
    assert len(messages) == 2
    assert all(msg["success"] is False for msg in messages)


async def test_head_and_tail_capabilities(harness, tmp_path, monkeypatch):
    sample = tmp_path / "sample.txt"
    sample.write_text(
        "".join(f"line-{i}\n" for i in range(1, 16)),
        encoding="utf-8",
        newline="\n",
    )
    monkeypatch.setenv("EULA_HT_DIR", str(tmp_path))
    env_path = (
        "%EULA_HT_DIR%\\sample.txt"
        if sys.platform == "win32"
        else "$EULA_HT_DIR/sample.txt"
    )

    # Default head (10 lines) with env expansion
    task = await _run_capability(
        harness, HeadCapability, head_capability, path=env_path
    )
    assert task.state == TaskState.SUCCEEDED
    assert (await _events(harness, task))[-1].message == "".join(
        f"line-{i}\n" for i in range(1, 11)
    )

    # Custom head lines and lines=0
    task = await _run_capability(
        harness, HeadCapability, head_capability, path=str(sample), lines=3
    )
    assert task.state == TaskState.SUCCEEDED
    assert (await _events(harness, task))[-1].message == "line-1\nline-2\nline-3\n"

    task = await _run_capability(
        harness, HeadCapability, head_capability, path=str(sample), lines=0
    )
    assert task.state == TaskState.SUCCEEDED
    assert (await _events(harness, task))[-1].message == ""

    # Default tail (10 lines)
    task = await _run_capability(
        harness, TailCapability, tail_capability, path=env_path
    )
    assert task.state == TaskState.SUCCEEDED
    assert (await _events(harness, task))[-1].message == "".join(
        f"line-{i}\n" for i in range(6, 16)
    )

    # Custom tail lines and lines=0
    task = await _run_capability(
        harness, TailCapability, tail_capability, path=str(sample), lines=2
    )
    assert task.state == TaskState.SUCCEEDED
    assert (await _events(harness, task))[-1].message == "line-14\nline-15\n"

    task = await _run_capability(
        harness, TailCapability, tail_capability, path=str(sample), lines=0
    )
    assert task.state == TaskState.SUCCEEDED
    assert (await _events(harness, task))[-1].message == ""

    # Missing file and invalid UTF-8 fail cleanly
    missing = tmp_path / "does_not_exist.txt"
    for cap_cls, cap_fn in (
        (HeadCapability, head_capability),
        (TailCapability, tail_capability),
    ):
        failed = await _run_capability(harness, cap_cls, cap_fn, path=str(missing))
        assert failed.state == TaskState.FAILED

    binary = tmp_path / "invalid.bin"
    binary.write_bytes(b"\xff\xfe\xfd\x80\x81")
    for cap_cls, cap_fn in (
        (HeadCapability, head_capability),
        (TailCapability, tail_capability),
    ):
        failed = await _run_capability(harness, cap_cls, cap_fn, path=str(binary))
        assert failed.state == TaskState.FAILED

    # Option validation rejects negative line counts
    with pytest.raises(AgentCapabilityOptionValueValidationError):
        await _run_capability(
            harness, HeadCapability, head_capability, path=str(sample), lines=-1
        )
    with pytest.raises(AgentCapabilityOptionValueValidationError):
        await _run_capability(
            harness, TailCapability, tail_capability, path=str(sample), lines=-1
        )


async def test_find_capability(harness, tmp_path):
    root = tmp_path / "tree"
    root.mkdir()
    (root / "alpha.py").write_text("print(1)\n", encoding="utf-8")
    (root / "README.md").write_text("# doc\n", encoding="utf-8")
    sub = root / "sub"
    sub.mkdir()
    (sub / "test_beta.py").write_text("def test_x(): pass\n", encoding="utf-8")
    deep = sub / "deep"
    deep.mkdir()
    (deep / "nested.py").write_text("x = 1\n", encoding="utf-8")
    ignored = root / "node_modules"
    ignored.mkdir()
    (ignored / "skip.py").write_text("skip\n", encoding="utf-8")

    # Symlink loop must not cause infinite recursion
    loop_link = sub / "loop"
    has_symlink = False
    try:
        os.symlink(root, loop_link, target_is_directory=True)
        has_symlink = True
    except OSError:
        if sys.platform != "win32":
            raise

    # Name glob + type + exclude_dirs
    task = await _run_capability(
        harness,
        FindCapability,
        find_capability,
        paths=[str(root)],
        name="*.py",
        type="f",
        exclude_dirs=["node_modules"],
    )
    assert task.state == TaskState.SUCCEEDED
    final = (await _events(harness, task))[-1]
    assert final.data["matches"] == [
        str(root / "alpha.py"),
        str(sub / "test_beta.py"),
        str(deep / "nested.py"),
    ]

    # max_depth=1 only visits immediate children
    task = await _run_capability(
        harness,
        FindCapability,
        find_capability,
        paths=[str(root)],
        type="f",
        max_depth=1,
    )
    assert task.state == TaskState.SUCCEEDED
    final = (await _events(harness, task))[-1]
    assert final.data["matches"] == [
        str(root / "README.md"),
        str(root / "alpha.py"),
    ]

    # regex with forward slashes + ignore_case
    task = await _run_capability(
        harness,
        FindCapability,
        find_capability,
        paths=[str(root)],
        regex=r"sub/TEST_.*\.py$",
        ignore_case=True,
    )
    assert task.state == TaskState.SUCCEEDED
    final = (await _events(harness, task))[-1]
    assert final.data["matches"] == [str(sub / "test_beta.py")]

    # type="l" finds symlink when supported
    if has_symlink:
        task = await _run_capability(
            harness,
            FindCapability,
            find_capability,
            paths=[str(root)],
            type="l",
        )
        assert task.state == TaskState.SUCCEEDED
        assert (await _events(harness, task))[-1].data["matches"] == [str(loop_link)]

    # Invalid regex and nonexistent root fail
    bad_re = await _run_capability(
        harness,
        FindCapability,
        find_capability,
        paths=[str(root)],
        regex="[unclosed",
    )
    assert bad_re.state == TaskState.FAILED

    missing = await _run_capability(
        harness,
        FindCapability,
        find_capability,
        paths=[str(root / "no_such_dir")],
    )
    assert missing.state == TaskState.FAILED


async def test_grep_capability(harness, tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    py_file = src / "app.py"
    py_file.write_text(
        "def Hello():\n    return 'world'\ndef bye():\n", encoding="utf-8"
    )
    txt_file = src / "notes.txt"
    txt_file.write_text("hello [literal]\nother line\n", encoding="utf-8")
    skip_dir = src / ".git"
    skip_dir.mkdir()
    (skip_dir / "config.py").write_text("def Hello(): pass\n", encoding="utf-8")

    # Binary file (NUL byte) must be skipped
    bin_file = src / "blob.py"
    bin_file.write_bytes(b"def Hello():\x00binary")

    # UTF-8 BOM and UTF-16 LE BOM files are decoded properly
    utf8_bom = src / "utf8_bom.txt"
    utf8_bom.write_bytes(b"\xef\xbb\xbfhello bom\n")
    utf16_bom = src / "utf16_bom.txt"
    utf16_bom.write_bytes("hello utf16\n".encode("utf-16"))

    # Recursive search with include, exclude_dirs, ignore_case, line_number
    task = await _run_capability(
        harness,
        GrepCapability,
        grep_capability,
        pattern=r"def\s+\w+",
        paths=[str(src)],
        recursive=True,
        line_number=True,
        include=["*.py"],
        exclude_dirs=[".git"],
    )
    assert task.state == TaskState.SUCCEEDED
    final = (await _events(harness, task))[-1]
    assert final.message == f"{py_file}:1:def Hello():\n{py_file}:3:def bye():"
    assert len(final.data["matches"]) == 2

    # files_with_matches + ignore_case across UTF-8, UTF-8 BOM, UTF-16 BOM (skips binary)
    task = await _run_capability(
        harness,
        GrepCapability,
        grep_capability,
        pattern="hello",
        paths=[str(src)],
        recursive=True,
        ignore_case=True,
        files_with_matches=True,
        exclude_dirs=[".git"],
    )
    assert task.state == TaskState.SUCCEEDED
    final = (await _events(harness, task))[-1]
    assert final.message.splitlines() == [
        str(py_file),
        str(txt_file),
        str(utf16_bom),
        str(utf8_bom),
    ]

    # fixed_strings + count + invert_match on single file (no filename prefix)
    task = await _run_capability(
        harness,
        GrepCapability,
        grep_capability,
        pattern="[literal]",
        paths=[str(txt_file)],
        fixed_strings=True,
        count=True,
    )
    assert task.state == TaskState.SUCCEEDED
    assert (await _events(harness, task))[-1].message == "1"

    task = await _run_capability(
        harness,
        GrepCapability,
        grep_capability,
        pattern="[literal]",
        paths=[str(txt_file)],
        fixed_strings=True,
        invert_match=True,
    )
    assert task.state == TaskState.SUCCEEDED
    assert (await _events(harness, task))[-1].message == "other line"

    # Directory without recursive=True fails
    dir_fail = await _run_capability(
        harness, GrepCapability, grep_capability, pattern="hello", paths=[str(src)]
    )
    assert dir_fail.state == TaskState.FAILED

    # Invalid regex fails
    bad_re = await _run_capability(
        harness, GrepCapability, grep_capability, pattern="[bad", paths=[str(txt_file)]
    )
    assert bad_re.state == TaskState.FAILED


async def test_python_conditional_compile_stitches_only_selected_capabilities():
    from consortium.extensions.agents.consortium.eula.python.agent_source.assembler import (
        ALL_CAPABILITIES,
        assemble_agent_source,
    )

    # Assemble with only cat + head: search/process helpers and unrelated capabilities are omitted.
    subset_source = assemble_agent_source(enabled_capabilities=["cat", "head"])
    assert "def cat_capability(" in subset_source
    assert "def head_capability(" in subset_source
    assert "def shell_capability(" not in subset_source
    assert "def ps_capability(" not in subset_source
    assert "def _walk_entries(" not in subset_source
    assert "def _list_processes(" not in subset_source
    assert "import zlib" not in subset_source
    assert "import shutil" not in subset_source

    # The stitched script compiles cleanly and its Agent reports the exact subset.
    namespace: dict = {}
    exec(compile(subset_source, "<stitched-eula>", "exec"), namespace)
    registered_payloads: list[dict] = []

    class _Stop(BaseException):
        pass

    class _Conn:
        sleep_time = 0.0
        sleep_time_jitter = 0.0

        def register_with_listener(self, agent_data):
            registered_payloads.append(agent_data)
            raise _Stop

    agent = namespace["Agent"](
        connection=_Conn(),
        module_loader=namespace["ModuleLoader"](),
    )
    with pytest.raises(_Stop):
        agent.run_agent()

    assert len(registered_payloads) == 1
    assert registered_payloads[0]["supported_capabilities"] == ["cat", "head"]

    # Generator BuildAgent honors the template `capabilities` toggle option.
    exported: list[dict] = []

    class _PayloadsService:
        async def create_file(self, **kwargs):
            exported.append(kwargs)

    template = AgentTemplate()
    template._services = make_extension_services(payloads=_PayloadsService())
    cap_selection = {cap: (cap in {"pwd", "find"}) for cap in ALL_CAPABILITIES}
    generator = template.create_agent_generator(
        parameters={"capabilities": cap_selection, "format": "script"}
    )
    await generator.start()
    await generator.wait_until_stopped()

    assert len(exported) == 1
    generated_script = exported[0]["content"]
    assert "def pwd_capability(" in generated_script
    assert "def find_capability(" in generated_script
    assert "def _walk_entries(" in generated_script
    assert "def grep_capability(" not in generated_script
    assert "def shell_capability(" not in generated_script


async def test_python_agent_e2e_over_websocket_listener(tmp_path):
    import asyncio
    from unittest.mock import AsyncMock, MagicMock

    from consortium.extensions.handlers.consortium.eula.agent_handler import (
        AgentHandler,
    )
    from consortium.extensions.listeners.consortium.ws.listener import (
        Listener as WSListener,
    )

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]

    # Generate a real Python agent script configured for transport="ws".
    exported: list[dict] = []

    class _PayloadsService:
        async def create_file(self, **kwargs):
            exported.append(kwargs)

    template = AgentTemplate()
    template._services = make_extension_services(payloads=_PayloadsService())
    generator = template.create_agent_generator(
        parameters={
            "transport": "ws",
            "remote_host": "127.0.0.1",
            "remote_port": port,
            "ws_url_paths": ["/ws-py"],
            "sleep_time": 0.05,
            "sleep_time_jitter": 0.0,
            "format": "script",
        }
    )
    await generator.start()
    await generator.wait_until_stopped()
    assert len(exported) == 1
    script_path = tmp_path / "eula_ws_agent.py"
    script_path.write_text(exported[0]["content"], encoding="utf-8")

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

        upload_src = tmp_path / "ws_upload.bin"
        upload_src.write_bytes(b"ws-python-binary-payload!" * 64)
        assets_service = MagicMock()
        assets_service.get.return_value = SimpleNamespace(
            name="ws_upload.bin",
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
                "ws_url_paths": ["/ws-py"],
                "heartbeat": 0.0,
                "enable_staging": False,
                "staging_url_path_prefixes": ["/stage"],
            }
        )
        async with harness.running_listener(listener):
            proc = await asyncio.create_subprocess_exec(
                sys.executable,
                str(script_path),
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

                sample = tmp_path / "ws_sample.txt"
                sample.write_bytes(b"ws-py-hello\n")
                t, entries = await _run("cat", {"path": str(sample)})
                assert t.state == TaskState.SUCCEEDED
                assert any("ws-py-hello" in e.message for e in entries)

                t, _ = await _run("ping", {"iterations": 2, "timeout": 5.0})
                assert t.state == TaskState.SUCCEEDED

                t, _ = await _run("download", {"source": str(sample)})
                assert t.state == TaskState.SUCCEEDED
                assert downloaded_artifacts == [("ws_sample.txt", b"ws-py-hello\n")]

                upload_dest = tmp_path / "ws_uploaded.bin"
                t, _ = await _run(
                    "upload",
                    {"source_asset": "asset-1", "destination": str(upload_dest)},
                )
                assert t.state == TaskState.SUCCEEDED
                assert upload_dest.read_bytes() == upload_src.read_bytes()

                t, _ = await _run("disconnect", {"duration": 0.0})
                assert t.state == TaskState.SUCCEEDED
                agent = await harness.wait_for_agent(replacing=agent)

                t, _ = await _run("kill")
                assert t.state == TaskState.SUCCEEDED
                assert await asyncio.wait_for(proc.wait(), timeout=5.0) == 0
            finally:
                if proc.returncode is None:
                    proc.kill()
                    await proc.wait()


async def test_python_agent_generator_oneliner_uses_zlib_compression():
    import base64
    import re
    import zlib

    created_payloads = []

    class _PayloadsService:
        async def create_file(self, **kwargs):
            created_payloads.append(kwargs)

    template = AgentTemplate()
    template._services = make_extension_services(payloads=_PayloadsService())
    generator = template.create_agent_generator(
        parameters={
            "format": "oneliner",
            "filename": "beacon",
            "remote_host": "127.0.0.1",
            "remote_port": 1337,
        }
    )

    await generator.start()
    await generator.wait_until_stopped()

    assert len(created_payloads) == 1
    assert created_payloads[0]["name"] == "beacon.txt"
    oneliner = created_payloads[0]["content"]
    assert oneliner.startswith('python -c "import base64,zlib;exec(zlib.decompress(')
    assert len(oneliner) < 32767

    match = re.search(r"base64\.b64decode\('([^']+)'\)", oneliner)
    assert match is not None
    decompressed = zlib.decompress(base64.b64decode(match.group(1))).decode("utf-8")
    compile(decompressed, "agent.py", "exec")
    assert "REMOTE_HOST = '127.0.0.1'" in decompressed
    assert "REMOTE_PORT = 1337" in decompressed
