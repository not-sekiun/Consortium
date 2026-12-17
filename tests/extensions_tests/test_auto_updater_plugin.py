import asyncio
import pathlib
import stat
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from consortium.api.models.enums import EventLogEntryType
from consortium.extensions.plugins.auto_updater import plugin as auto_updater
from consortium.server.models.server_models import ReleaseFileModel

pytestmark = pytest.mark.anyio

_RELEASE_JSON = (
    b'{"version": "0.1.0", "codename": "Raiden", '
    b'"datetime_released": "2026-08-06T20:46:09Z"}'
)


@pytest.fixture
def anyio_backend():
    return "asyncio"


def _release(version: str) -> ReleaseFileModel:
    return ReleaseFileModel(version=version, codename="Test", datetime_released=None)


def _reported(plugin, entry_type):
    """The messages of the plugin's event log entries of `entry_type`."""
    return [
        entry.message
        for entry in plugin.event_logger.get_events(limit=1000)
        if entry.event_type == entry_type
    ]


# --- The pure decisions ---


@pytest.mark.parametrize(
    ("latest", "current", "newer"),
    [
        ("0.1.0", "0.1.0a1", True),
        ("0.1.0a2", "0.1.0a1", True),
        ("0.1.0a1", "0.1.0a1", False),
        ("0.1.0a1", "0.1.0", False),
        # Compared as versions, not as strings.
        ("0.10.0", "0.9.0", True),
    ],
)
def test_releases_are_ordered_by_version(latest, current, newer):
    assert (
        auto_updater.is_newer_release(
            latest=_release(latest), current=_release(current)
        )
        is newer
    )


def test_the_published_release_file_is_parsed():
    release = auto_updater.parse_release(_RELEASE_JSON)
    assert (release.version, release.codename) == ("0.1.0", "Raiden")


@pytest.mark.parametrize(
    "raw", ["not json", '{"version": "0.1.0"}', "<html></html>", b"\xff\xfe"]
)
def test_an_invalid_release_file_is_rejected(raw):
    with pytest.raises(ValueError):
        auto_updater.parse_release(raw)


@pytest.mark.parametrize(
    ("answer", "update"),
    [
        ("y", True),
        (" Yes ", True),
        ("", False),
        ("n", False),
        ("NO", False),
        ("maybe", None),
    ],
)
def test_the_update_prompt_defaults_to_no(answer, update):
    assert auto_updater.wants_update(answer) is update


# --- Checking for an update, offering it and running it ---


@pytest.fixture
async def release_server(monkeypatch):
    responses = {}

    async def handler(request):
        status, body, delay = responses["release"]
        await asyncio.sleep(delay)
        return web.Response(status=status, body=body)

    app = web.Application()
    app.router.add_get("/release.json", handler)
    server = TestServer(app)
    await server.start_server()
    monkeypatch.setattr(
        auto_updater, "LATEST_RELEASE_URL", str(server.make_url("/release.json"))
    )
    try:
        yield responses
    finally:
        await server.close()


def _step(name, record, exit_code=0):
    """A command that records its name and working directory, then exits."""
    return [
        sys.executable,
        "-c",
        f"import os; f = open({str(record)!r}, 'a'); "
        f"f.write({name!r} + '|' + os.getcwd() + '\\n'); f.close(); "
        f"raise SystemExit({exit_code})",
    ]


def _ran(record):
    """The steps that ran, with the directory each ran in."""
    if not record.exists():
        return []
    return [
        (name, pathlib.Path(cwd))
        for name, cwd in (line.split("|") for line in record.read_text().splitlines())
    ]


def _plugin(
    tmp_path,
    monkeypatch,
    release_server,
    latest="0.1.0",
    answers=(),
    tty=True,
    pull=None,
    install=None,
):
    """A plugin on release 0.1.0a1 whose project root is `tmp_path`.

    The published release is `latest`. The pull and install commands record that they
    ran in `tmp_path / "ran.log"`, unless `pull` or `install` replace them.
    """
    release_server["release"] = (200, _release(latest).model_dump_json().encode(), 0)
    plugin = auto_updater.Plugin()
    plugin._services = SimpleNamespace(
        paths_service=SimpleNamespace(consortium_root=tmp_path),
        release_service=SimpleNamespace(release=_release("0.1.0a1")),
    )
    record = tmp_path / "ran.log"
    monkeypatch.setattr(auto_updater, "PULL_COMMAND", pull or _step("pull", record))
    monkeypatch.setattr(
        auto_updater, "INSTALL_COMMAND", install or _step("install", record)
    )
    session = MagicMock()
    session.prompt_async = AsyncMock(side_effect=list(answers))
    monkeypatch.setattr(
        auto_updater.prompt_toolkit, "PromptSession", MagicMock(return_value=session)
    )
    monkeypatch.setattr(auto_updater, "_is_interactive", lambda: tty)
    return plugin, session, record


async def test_accepting_an_update_pulls_then_installs_in_the_project_root(
    tmp_path, monkeypatch, release_server
):
    plugin, _, record = _plugin(tmp_path, monkeypatch, release_server, answers=["y"])

    await plugin.on_running()

    assert _ran(record) == [("pull", tmp_path), ("install", tmp_path)]
    assert len(_reported(plugin, EventLogEntryType.SUCCESS)) == 1
    assert _reported(plugin, EventLogEntryType.FAILURE) == []


def test_the_install_keeps_packages_it_does_not_manage():
    assert "--inexact" in auto_updater.INSTALL_COMMAND


@pytest.mark.parametrize(
    ("status", "body", "names"),
    [
        (404, b"Not Found", "404"),
        (200, b"<html>captive portal</html>", None),
        (200, b"\xff\xfe\x00", None),
    ],
)
async def test_a_bad_answer_is_reported_and_nothing_is_offered(
    tmp_path, monkeypatch, release_server, status, body, names
):
    plugin, session, record = _plugin(tmp_path, monkeypatch, release_server)
    release_server["release"] = (status, body, 0)

    await plugin.on_running()

    (failure,) = _reported(plugin, EventLogEntryType.FAILURE)
    if names is not None:
        assert names in failure
    session.prompt_async.assert_not_awaited()
    assert _ran(record) == []


async def test_a_slow_answer_times_out(tmp_path, monkeypatch, release_server):
    monkeypatch.setattr(auto_updater, "REQUEST_TIMEOUT_SECONDS", 0.1)
    plugin, session, _ = _plugin(tmp_path, monkeypatch, release_server)
    release_server["release"] = (200, _RELEASE_JSON, 1)

    await plugin.on_running()

    (failure,) = _reported(plugin, EventLogEntryType.FAILURE)
    assert "0.1" in failure
    session.prompt_async.assert_not_awaited()


async def test_a_dropped_connection_is_reported(tmp_path, monkeypatch, release_server):
    # A server that hangs up at once fails fast, unlike a refused port, which Windows
    # retries for seconds.
    async def hang_up(reader, writer):
        writer.close()

    server = await asyncio.start_server(hang_up, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    monkeypatch.setattr(
        auto_updater, "LATEST_RELEASE_URL", f"http://127.0.0.1:{port}/release.json"
    )
    # A timeout no other failure would name.
    monkeypatch.setattr(auto_updater, "REQUEST_TIMEOUT_SECONDS", 7.25)
    plugin, session, _ = _plugin(tmp_path, monkeypatch, release_server)
    try:
        await plugin.on_running()
    finally:
        server.close()
        await server.wait_closed()

    # Reported as a failed connection, not as a timeout.
    (failure,) = _reported(plugin, EventLogEntryType.FAILURE)
    assert "7.25" not in failure
    session.prompt_async.assert_not_awaited()


async def test_an_unclear_answer_is_asked_again_and_no_changes_nothing(
    tmp_path, monkeypatch, release_server
):
    plugin, session, record = _plugin(
        tmp_path, monkeypatch, release_server, answers=["maybe", ""]
    )

    await plugin.on_running()

    assert session.prompt_async.await_count == 2
    assert _ran(record) == []


@pytest.mark.parametrize("interruption", [KeyboardInterrupt, EOFError])
async def test_interrupting_the_prompt_declines_the_update(
    tmp_path, monkeypatch, release_server, interruption
):
    plugin, _, record = _plugin(
        tmp_path, monkeypatch, release_server, answers=[interruption()]
    )

    await plugin.on_running()

    assert _ran(record) == []


async def test_without_a_terminal_nothing_is_asked_or_run(
    tmp_path, monkeypatch, release_server
):
    plugin, session, record = _plugin(tmp_path, monkeypatch, release_server, tty=False)

    await plugin.on_running()

    session.prompt_async.assert_not_awaited()
    assert _ran(record) == []
    assert len(_reported(plugin, EventLogEntryType.WARNING)) == 1


async def test_nothing_is_offered_when_already_on_the_latest_release(
    tmp_path, monkeypatch, release_server
):
    plugin, session, record = _plugin(
        tmp_path, monkeypatch, release_server, latest="0.1.0a1"
    )

    await plugin.on_running()

    session.prompt_async.assert_not_awaited()
    assert _ran(record) == []


async def test_missing_tools_are_reported_before_anything_is_asked_or_run(
    tmp_path, monkeypatch, release_server
):
    plugin, session, record = _plugin(
        tmp_path,
        monkeypatch,
        release_server,
        answers=["y"],
        pull=["consortium-no-such-git"],
        install=["consortium-no-such-uv"],
    )

    await plugin.on_running()

    session.prompt_async.assert_not_awaited()
    (failure,) = _reported(plugin, EventLogEntryType.FAILURE)
    assert "consortium-no-such-git" in failure
    assert "consortium-no-such-uv" in failure


async def test_an_invalid_published_version_is_reported(
    tmp_path, monkeypatch, release_server
):
    plugin, session, _ = _plugin(
        tmp_path, monkeypatch, release_server, latest="not-a-version"
    )

    await plugin.on_running()

    (failure,) = _reported(plugin, EventLogEntryType.FAILURE)
    assert "not-a-version" in failure
    session.prompt_async.assert_not_awaited()


@pytest.mark.parametrize(
    ("failing", "ran"), [("pull", ["pull"]), ("install", ["pull", "install"])]
)
async def test_a_failed_step_stops_the_update(
    tmp_path, monkeypatch, release_server, failing, ran
):
    steps = {failing: _step(failing, tmp_path / "ran.log", exit_code=1)}
    plugin, _, record = _plugin(
        tmp_path, monkeypatch, release_server, answers=["y"], **steps
    )

    await plugin.on_running()

    assert [name for name, _ in _ran(record)] == ran
    assert len(_reported(plugin, EventLogEntryType.FAILURE)) == 1
    assert _reported(plugin, EventLogEntryType.SUCCESS) == []


async def test_a_terminal_that_cannot_host_a_prompt_declines(
    tmp_path, monkeypatch, release_server
):
    plugin, _, record = _plugin(tmp_path, monkeypatch, release_server)
    monkeypatch.setattr(
        auto_updater.prompt_toolkit,
        "PromptSession",
        MagicMock(side_effect=RuntimeError("No Windows console found")),
    )

    await plugin.on_running()

    assert _ran(record) == []
    (warning,) = _reported(plugin, EventLogEntryType.WARNING)
    assert "No Windows console found" in warning


async def test_stopping_the_plugin_interrupts_the_prompt(
    tmp_path, monkeypatch, release_server
):
    plugin, session, record = _plugin(tmp_path, monkeypatch, release_server)
    asked = asyncio.Event()

    async def wait_for_an_answer(_message):
        asked.set()
        await asyncio.Event().wait()

    session.prompt_async = wait_for_an_answer
    running = asyncio.create_task(plugin.on_running())
    await asyncio.wait_for(asked.wait(), timeout=5)

    plugin.stop_event.set()

    await asyncio.wait_for(running, timeout=5)
    assert _ran(record) == []


async def test_a_failed_command_reports_its_exit_code_and_all_its_output(
    tmp_path, monkeypatch, release_server
):
    plugin, _, record = _plugin(
        tmp_path,
        monkeypatch,
        release_server,
        answers=["y"],
        pull=[
            sys.executable,
            "-c",
            # Built at run time, so the report cannot have them from the command.
            "import os, sys; print(os.getcwd()); "
            "print('to ' + 'stderr', file=sys.stderr); sys.exit(30 + 7)",
        ],
    )

    await plugin.on_running()

    (failure,) = _reported(plugin, EventLogEntryType.FAILURE)
    assert "37" in failure
    assert str(tmp_path) in failure
    assert "to stderr" in failure
    assert _ran(record) == []


async def test_a_command_cannot_prompt_for_input(tmp_path, monkeypatch, release_server):
    # Exits 0 only if git prompting is disabled and stdin is at end of file at once.
    plugin, _, _ = _plugin(
        tmp_path,
        monkeypatch,
        release_server,
        answers=["y"],
        pull=[
            sys.executable,
            "-c",
            "import os, sys; "
            "sys.exit(0 if os.environ.get('GIT_TERMINAL_PROMPT') == '0' "
            "and sys.stdin.read() == '' else 1)",
        ],
    )

    await asyncio.wait_for(plugin.on_running(), timeout=10)

    assert _reported(plugin, EventLogEntryType.FAILURE) == []
    assert len(_reported(plugin, EventLogEntryType.SUCCESS)) == 1


async def test_a_command_that_cannot_start_is_reported(
    tmp_path, monkeypatch, release_server
):
    # Found on PATH as an executable, but not one the system can run.
    not_a_program = tmp_path / "not-a-program.exe"
    not_a_program.write_bytes(b"not a program")
    not_a_program.chmod(not_a_program.stat().st_mode | stat.S_IXUSR)
    plugin, _, record = _plugin(
        tmp_path,
        monkeypatch,
        release_server,
        answers=["y"],
        pull=[str(not_a_program)],
    )

    await plugin.on_running()

    (failure,) = _reported(plugin, EventLogEntryType.FAILURE)
    assert str(not_a_program) in failure
    assert _ran(record) == []


async def test_stopping_the_plugin_kills_a_running_command(
    tmp_path, monkeypatch, release_server
):
    started = tmp_path / "started"
    finished = tmp_path / "finished"
    plugin, _, record = _plugin(
        tmp_path,
        monkeypatch,
        release_server,
        answers=["y"],
        pull=[
            sys.executable,
            "-c",
            f"import time, pathlib; pathlib.Path({str(started)!r}).touch(); "
            f"time.sleep(1); pathlib.Path({str(finished)!r}).touch()",
        ],
    )
    running = asyncio.create_task(plugin.on_running())
    async with asyncio.timeout(10):
        while not started.exists():
            await asyncio.sleep(0.01)

    plugin.stop_event.set()
    await asyncio.wait_for(running, timeout=5)
    # Well past the point the command would have finished had it not been killed.
    await asyncio.sleep(2)

    assert not finished.exists()
    assert _ran(record) == []
