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
    kill_capability,
    open_capability,
    pkill_capability,
    ps_capability,
    rm_capability,
    shell_capability,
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
from consortium.framework.agents.agent_message_models import (
    Payload,
    TaskOutputMessageModel,
)
from consortium.framework.framework_exceptions.agent_templates_framework_exceptions import (
    AgentTemplateOptionValueValidationError,
)
from consortium.server.exceptions.object_exceptions.agent_object_exceptions import (
    AgentCapabilityOptionValueValidationError,
    AgentCapabilityValidatingFunctionError,
)
from consortium.server.objects.task_objects import TaskState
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
    agent = harness.register_agent()
    task = await harness.agents_service.task_agent_by_agent_id(
        agent_id=agent.agent_id, command=capability_cls.name, arguments=arguments
    )
    launch = await harness.agents_service.get_next_task_message_by_task_id(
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
        task = await harness.tasks_service.get_task_by_task_id(task_id=task.task_id)
        if task.state != TaskState.RUNNING:
            break
        await harness.agents_service.dispatch_task_output_message(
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
    page = await harness.tasks_service.read_event_log_page(task_id=task.task_id)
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
    )

    assert task.state == TaskState.SUCCEEDED, task.error
    assert os.getcwd() == before_cwd
    assert any(
        "ran_compound" in entry.message for entry in await _events(harness, task)
    )


@pytest.mark.parametrize("bad_timeout", [0, -5])
async def test_shell_rejects_non_positive_timeout(harness, bad_timeout):
    harness.offer(ShellCapability)
    agent = harness.register_agent()

    with pytest.raises(AgentCapabilityOptionValueValidationError):
        await harness.agents_service.task_agent_by_agent_id(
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
        async def create_payload_file(self, **kwargs):
            created_payloads.append(kwargs)

    template = AgentTemplate()
    template._services = make_extension_services(payloads_service=_PayloadsService())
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
    agent = harness.register_agent()

    # delay.duration has a concrete default (1.0), so explicit None must be rejected.
    with pytest.raises(AgentCapabilityOptionValueValidationError):
        await harness.agents_service.task_agent_by_agent_id(
            agent_id=agent.agent_id, command="delay", arguments={"duration": None}
        )

    # download.name has default_value=None, so explicit None remains valid.
    task = await harness.agents_service.task_agent_by_agent_id(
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
    agent = harness.register_agent()
    with pytest.raises(AgentCapabilityOptionValueValidationError):
        await harness.agents_service.task_agent_by_agent_id(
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
    agent = harness.register_agent()

    with pytest.raises(AgentCapabilityOptionValueValidationError):
        await harness.agents_service.task_agent_by_agent_id(
            agent_id=agent.agent_id, command="pkill", arguments={"pids": [bad_pid]}
        )

    with pytest.raises(AgentCapabilityOptionValueValidationError):
        await harness.agents_service.task_agent_by_agent_id(
            agent_id=agent.agent_id, command="pkill", arguments={"name": ""}
        )

    with pytest.raises(AgentCapabilityValidatingFunctionError):
        await harness.agents_service.task_agent_by_agent_id(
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
