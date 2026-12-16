import asyncio
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from consortium.extensions.plugins.auto_updater import plugin as auto_updater
from consortium.framework.services import ReleaseInfo

pytestmark = pytest.mark.anyio

_RELEASE_JSON = (
    b'{"version": "0.1.0", "codename": "Raiden", '
    b'"datetime_released": "2026-08-06T20:46:09Z"}'
)


@pytest.fixture
def anyio_backend():
    return "asyncio"


def _release(version: str) -> ReleaseInfo:
    return ReleaseInfo(version=version, codename="Test", datetime_released=None)


def _failures(plugin) -> str:
    return " ".join(
        str(call.args[0]) for call in plugin.event_logger.failure.call_args_list
    )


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


# --- Fetching the published release ---


def _new_plugin():
    plugin = auto_updater.Plugin()
    plugin.event_logger = MagicMock()
    return plugin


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


async def test_the_latest_release_is_fetched(release_server):
    release_server["release"] = (200, _RELEASE_JSON, 0)

    release = await _new_plugin()._get_latest_release()

    assert release is not None
    assert release.version == "0.1.0"


@pytest.mark.parametrize(
    ("status", "body", "reason"),
    [
        (404, b"Not Found", "HTTP status 404"),
        (200, b"<html>captive portal</html>", "not a valid release"),
        (200, b"\xff\xfe\x00", "not a valid release"),
    ],
)
async def test_a_bad_answer_is_reported_and_yields_no_release(
    release_server, status, body, reason
):
    release_server["release"] = (status, body, 0)
    plugin = _new_plugin()

    assert await plugin._get_latest_release() is None
    assert reason in _failures(plugin)


async def test_a_slow_answer_times_out(release_server, monkeypatch):
    monkeypatch.setattr(auto_updater, "REQUEST_TIMEOUT_SECONDS", 0.1)
    release_server["release"] = (200, _RELEASE_JSON, 1)
    plugin = _new_plugin()

    assert await plugin._get_latest_release() is None
    assert "no answer within 0.1 seconds" in _failures(plugin)


async def test_a_dropped_connection_is_reported(monkeypatch):
    # A server that hangs up at once fails fast, unlike a refused port, which Windows
    # retries for seconds.
    async def hang_up(reader, writer):
        writer.close()

    server = await asyncio.start_server(hang_up, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    monkeypatch.setattr(
        auto_updater, "LATEST_RELEASE_URL", f"http://127.0.0.1:{port}/release.json"
    )
    plugin = _new_plugin()
    try:
        assert await plugin._get_latest_release() is None
    finally:
        server.close()
        await server.wait_closed()

    failures = _failures(plugin)
    assert "Failed to retrieve the latest release" in failures
    assert "no answer within" not in failures


# --- Offering and running the update ---


class _Runs:
    """Stands in for `Plugin._run`, recording commands and answering with results."""

    def __init__(self, results: dict[str, bool] | None = None):
        self.commands = []
        self.results = results or {}

    async def __call__(self, command, cwd):
        self.commands.append((command, cwd))
        return self.results.get(command[0], True)


def _plugin(
    tmp_path, monkeypatch, latest="0.1.0", answers=(), tty=True, runs=None, tools=True
):
    plugin = _new_plugin()
    # The plugin only uses the server API, so only that small surface is faked.
    plugin._services = SimpleNamespace(
        server_api=SimpleNamespace(
            consortium_root=tmp_path, release=_release("0.1.0a1")
        ),
    )
    monkeypatch.setattr(
        plugin, "_get_latest_release", AsyncMock(return_value=_release(latest))
    )
    session = MagicMock()
    session.prompt_async = AsyncMock(side_effect=list(answers))
    monkeypatch.setattr(
        auto_updater.prompt_toolkit, "PromptSession", MagicMock(return_value=session)
    )
    monkeypatch.setattr(auto_updater, "_is_interactive", lambda: tty)
    monkeypatch.setattr(
        auto_updater.shutil, "which", lambda name: f"/bin/{name}" if tools else None
    )
    runs = runs or _Runs()
    monkeypatch.setattr(plugin, "_run", runs)
    return plugin, session, runs


async def test_accepting_an_update_pulls_then_installs_in_the_project_root(
    tmp_path, monkeypatch
):
    plugin, _, runs = _plugin(tmp_path, monkeypatch, answers=["y"])

    await plugin.on_running()

    assert runs.commands == [
        (auto_updater.PULL_COMMAND, tmp_path),
        (auto_updater.INSTALL_COMMAND, tmp_path),
    ]
    assert "--inexact" in auto_updater.INSTALL_COMMAND
    plugin.event_logger.success.assert_called_once()


async def test_an_unclear_answer_is_asked_again_and_no_changes_nothing(
    tmp_path, monkeypatch
):
    plugin, session, runs = _plugin(tmp_path, monkeypatch, answers=["maybe", ""])

    await plugin.on_running()

    assert session.prompt_async.await_count == 2
    assert runs.commands == []


@pytest.mark.parametrize("interruption", [KeyboardInterrupt, EOFError])
async def test_interrupting_the_prompt_declines_the_update(
    tmp_path, monkeypatch, interruption
):
    plugin, _, runs = _plugin(tmp_path, monkeypatch, answers=[interruption()])

    await plugin.on_running()

    assert runs.commands == []


async def test_without_a_terminal_nothing_is_asked_or_run(tmp_path, monkeypatch):
    plugin, session, runs = _plugin(tmp_path, monkeypatch, tty=False)

    await plugin.on_running()

    session.prompt_async.assert_not_awaited()
    assert runs.commands == []
    plugin.event_logger.warning.assert_called_once()


async def test_nothing_is_offered_when_already_on_the_latest_release(
    tmp_path, monkeypatch
):
    plugin, session, runs = _plugin(tmp_path, monkeypatch, latest="0.1.0a1")

    await plugin.on_running()

    session.prompt_async.assert_not_awaited()
    assert runs.commands == []


async def test_missing_tools_are_reported_before_anything_is_asked_or_run(
    tmp_path, monkeypatch
):
    plugin, session, runs = _plugin(tmp_path, monkeypatch, tools=False)

    await plugin.on_running()

    session.prompt_async.assert_not_awaited()
    assert runs.commands == []
    assert "git, uv not on PATH" in _failures(plugin)


async def test_an_invalid_published_version_is_reported(tmp_path, monkeypatch):
    plugin, session, runs = _plugin(tmp_path, monkeypatch, latest="not-a-version")

    await plugin.on_running()

    assert "Cannot compare release versions" in _failures(plugin)
    session.prompt_async.assert_not_awaited()


@pytest.mark.parametrize(("failing", "ran"), [("git", 1), ("uv", 2)])
async def test_a_failed_step_stops_the_update(tmp_path, monkeypatch, failing, ran):
    runs = _Runs(results={failing: False})
    plugin, _, _ = _plugin(tmp_path, monkeypatch, answers=["y"], runs=runs)

    await plugin.on_running()

    assert len(runs.commands) == ran
    plugin.event_logger.success.assert_not_called()


async def test_no_release_means_nothing_is_offered(tmp_path, monkeypatch):
    plugin, session, runs = _plugin(tmp_path, monkeypatch)
    monkeypatch.setattr(plugin, "_get_latest_release", AsyncMock(return_value=None))

    await plugin.on_running()

    session.prompt_async.assert_not_awaited()
    assert runs.commands == []


async def test_a_terminal_that_cannot_host_a_prompt_declines(tmp_path, monkeypatch):
    plugin, _, runs = _plugin(tmp_path, monkeypatch)
    monkeypatch.setattr(
        auto_updater.prompt_toolkit,
        "PromptSession",
        MagicMock(side_effect=RuntimeError("No Windows console found")),
    )

    await plugin.on_running()

    assert runs.commands == []
    assert "No Windows console found" in str(plugin.event_logger.warning.call_args)


async def test_stopping_the_plugin_interrupts_the_prompt(tmp_path, monkeypatch):
    plugin, session, runs = _plugin(tmp_path, monkeypatch)
    asked = asyncio.Event()

    async def wait_for_an_answer(_message):
        asked.set()
        await asyncio.Event().wait()

    session.prompt_async = wait_for_an_answer
    running = asyncio.create_task(plugin.on_running())
    await asyncio.wait_for(asked.wait(), timeout=5)

    plugin.stop_event.set()

    await asyncio.wait_for(running, timeout=5)
    assert runs.commands == []


# --- Running a command ---


async def test_a_command_that_succeeds_reports_success(tmp_path):
    plugin = _new_plugin()

    assert await plugin._run([sys.executable, "-c", "pass"], cwd=tmp_path) is True
    plugin.event_logger.failure.assert_not_called()


async def test_a_failed_command_reports_its_exit_code_and_all_its_output(tmp_path):
    plugin = _new_plugin()
    command = [
        sys.executable,
        "-c",
        "import os, sys; print(os.getcwd()); "
        "print('to stderr', file=sys.stderr); sys.exit(3)",
    ]

    assert await plugin._run(command, cwd=tmp_path) is False

    failures = _failures(plugin)
    assert "exit code 3" in failures
    assert str(tmp_path) in failures
    assert "to stderr" in failures


async def test_a_command_cannot_prompt_for_input(tmp_path):
    plugin = _new_plugin()
    # Exits 0 only if git prompting is disabled and stdin is at end of file at once.
    command = [
        sys.executable,
        "-c",
        "import os, sys; "
        "sys.exit(0 if os.environ.get('GIT_TERMINAL_PROMPT') == '0' "
        "and sys.stdin.read() == '' else 1)",
    ]

    assert await asyncio.wait_for(plugin._run(command, cwd=tmp_path), timeout=10)


async def test_a_command_that_cannot_start_is_reported(tmp_path):
    plugin = _new_plugin()

    assert await plugin._run(["consortium-no-such-command"], cwd=tmp_path) is False
    assert "Cannot run `consortium-no-such-command`" in _failures(plugin)


async def test_cancelling_a_command_kills_it(tmp_path):
    plugin = _new_plugin()
    started = tmp_path / "started"
    finished = tmp_path / "finished"
    command = [
        sys.executable,
        "-c",
        f"import time, pathlib; pathlib.Path({str(started)!r}).touch(); "
        f"time.sleep(1); pathlib.Path({str(finished)!r}).touch()",
    ]
    task = asyncio.create_task(plugin._run(command, cwd=tmp_path))
    async with asyncio.timeout(10):
        while not started.exists():
            await asyncio.sleep(0.01)

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    # Well past the point the command would have finished had it not been killed.
    await asyncio.sleep(2)

    assert not finished.exists()
