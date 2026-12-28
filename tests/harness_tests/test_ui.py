import argparse
import asyncio
import io
import re
import signal
import threading
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest
from prompt_toolkit.application import create_app_session
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output.plain_text import PlainTextOutput

from consortium.api.models.server_models import ReleaseModel
from consortium.harness import start_harness
from consortium.harness.exceptions import (
    BackendUnavailableError,
    HarnessError,
)
from consortium.harness.permissions.policy import (
    Classification,
    Decision,
    Mode,
    Permissions,
    Risk,
    Verdict,
)
from consortium.harness.permissions.review import (
    Edit,
    Reject,
    ReviewDecision,
    Reviewer,
    ReviewItem,
)
from consortium.harness.servers import Servers
from consortium.harness.session import ServerDetails, ServerSession
from consortium.harness.ui.harness_ui import HarnessUI
from consortium.harness.ui.terminal import TerminalSupport
from tests.harness_tests.fakes import FakeConsortiumServer, running_server

pytestmark = pytest.mark.anyio


# Under TERM=dumb the UI switches to a plain line-oriented fallback without the live
# banner or status bar, so these tests declare an interactive terminal by default.
@pytest.fixture(autouse=True)
def _capable_terminal(monkeypatch):
    monkeypatch.setenv("TERM", "xterm-256color")


# Commands and prompts are given to the UI as lines, through `run_lines`. Only tests about
# the keyboard itself (typing ahead, Ctrl-C, hidden passwords) send keys through a pipe.

_LLM = "llm:\n  provider: ollama\n  model: llama3.2\n"


def _servers_yaml(**ports: int) -> str:
    return "servers:\n" + "".join(
        f"  {name}:\n    remote_host: 127.0.0.1\n    remote_port: {port}\n"
        "    username: admin\n    password: hunter2\n"
        for name, port in ports.items()
    )


_SERVER = _servers_yaml(lab=9999)


class _Engine:
    def __init__(
        self,
        config_path: Path,
        permissions: Permissions | None = None,
        servers: Servers | None = None,
    ) -> None:
        self.permissions = permissions
        self.servers = servers
        self.prompts: list[str] = []
        self.resets = 0
        self.summarized = False

    async def arun(self, prompt: str, reviewer: Reviewer) -> str:
        self.prompts.append(prompt)
        return f"reply to {prompt}"

    def reset(self) -> None:
        self.resets += 1


def _config(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "harness.yaml"
    path.write_text(text, encoding="utf-8")
    return path


class _TerminalOutput(PlainTextOutput):
    """Plain-text test output that starts a new line when the UI erases itself.

    Real terminals return to column 0 in ``Renderer.erase()`` before
    ``run_in_terminal()`` writes scrollback. ``PlainTextOutput`` ignores
    ``cursor_backward`` and ``erase_down``, which would otherwise leave its
    ``cursor_forward`` spaces glued to the start of the printed line.
    """

    def erase_down(self) -> None:
        self._buffer.append("\n")


async def _type(ui: HarnessUI, *lines: str) -> str:
    output = io.StringIO()
    with (
        create_pipe_input() as pipe_input,
        create_app_session(input=pipe_input, output=_TerminalOutput(output)),
    ):
        running = asyncio.ensure_future(ui.run())
        turn = 0
        for line in lines:
            turn = await asyncio.wait_for(ui.wait_for_input(after_turn=turn), 10)
            if line in ("\x03", "\x04"):
                pipe_input.send_text(line)
            else:
                pipe_input.send_text(f"{line}\r")
        await asyncio.wait_for(running, 10)
    return output.getvalue()


# Runs the UI on these lines, each once the one before it has been handled. This is the
# mode for terminals that cannot redraw, so no test waits for the screen.
@pytest.fixture
def run_lines(monkeypatch):
    async def run(ui: HarnessUI, *lines: str) -> str:
        monkeypatch.setenv("TERM", "dumb")
        monkeypatch.setattr("sys.stdin", io.StringIO("\n".join([*lines, ""])))
        output = io.StringIO()
        with create_app_session(output=PlainTextOutput(output)):
            await asyncio.wait_for(ui.run(), 10)
        return output.getvalue()

    return run


# Builds engines and keeps them in `engines`.
def _recording(engines: list[_Engine]) -> Callable[..., _Engine]:
    def engine_factory(
        config_path: Path, permissions: Permissions, servers: Servers | None = None
    ) -> _Engine:
        engines.append(_Engine(config_path, permissions, servers))
        return engines[-1]

    return engine_factory


async def _no_details(session: ServerSession) -> None:
    return None


_UNICODE_TERMINAL = TerminalSupport(colour_system="truecolor", unicode=True)
_ASCII_TERMINAL = TerminalSupport(colour_system=None, unicode=False)


# A UI whose banner does not reach a server, on a terminal that shows Unicode, unless a
# test says otherwise.
def _ui(
    config_path: Path,
    details_fetcher: Callable[
        [ServerSession], Awaitable[ServerDetails | None]
    ] = _no_details,
    terminal: TerminalSupport = _UNICODE_TERMINAL,
    approval_guard_seconds: float = 0.0,
    **overrides: Any,
) -> HarnessUI:
    return HarnessUI(
        config_path=config_path,
        details_fetcher=details_fetcher,
        terminal=terminal,
        approval_guard_seconds=approval_guard_seconds,
        **overrides,
    )


async def test_prompts_are_answered_by_the_loaded_model(tmp_path, run_lines):
    engines: list[_Engine] = []
    ui = _ui(_config(tmp_path, _LLM), engine_factory=_recording(engines))
    shown = await run_lines(ui, "Say hi")

    assert "reply to Say hi" in shown
    assert [engine.prompts for engine in engines] == [["Say hi"]]


async def test_clear_starts_a_new_conversation(tmp_path, run_lines):
    engines: list[_Engine] = []
    ui = _ui(_config(tmp_path, _LLM), engine_factory=_recording(engines))
    await run_lines(ui, "Say hi", "/clear")

    assert [engine.resets for engine in engines] == [1]


async def test_a_prompt_given_while_the_model_loads_waits_for_it(tmp_path, run_lines):
    given = threading.Event()

    # The model finishes loading only some time after the prompt has been given.
    def engine_factory(
        config_path: Path, permissions: Permissions, servers: Servers | None = None
    ) -> _Engine:
        assert given.wait(10)
        time.sleep(0.1)
        return _Engine(config_path, permissions)

    async def give(arguments: str) -> bool:
        given.set()
        return True

    ui = _ui(_config(tmp_path, _LLM), engine_factory=engine_factory)
    ui.register_command("/give", "Let the model load.", give)

    assert "reply to Say hi" in await run_lines(ui, "/give", "Say hi")


async def test_connects_and_disconnects_by_name_and_logs_out_of_the_rest(
    tmp_path, run_lines
):
    lab, prod = FakeConsortiumServer(), FakeConsortiumServer()
    async with running_server(fake=lab) as first, running_server(fake=prod) as second:
        servers = _servers_yaml(lab=first.remote_port, prod=second.remote_port)
        ui = _ui(_config(tmp_path, _LLM + servers), engine_factory=_Engine)
        # /servers logs in to the server opened at startup.
        shown = await run_lines(ui, "/servers", "/connect prod", "/disconnect lab")

    assert len(lab.logins) == len(prod.logins) == 1
    assert lab.logouts == prod.logouts == ["token-1"]
    assert "hunter2" not in shown


async def test_the_server_given_at_startup_is_connected_to_instead_of_the_first(
    tmp_path, run_lines
):
    lab, prod = FakeConsortiumServer(), FakeConsortiumServer()
    async with running_server(fake=lab) as first, running_server(fake=prod) as second:
        servers = _servers_yaml(lab=first.remote_port, prod=second.remote_port)
        ui = _ui(
            _config(tmp_path, _LLM + servers), engine_factory=_Engine, server="prod"
        )
        await run_lines(ui, "/servers")

    assert (len(lab.logins), len(prod.logins)) == (0, 1)


async def test_connecting_to_an_address_asks_for_the_password_without_showing_it(
    tmp_path,
):
    fake = FakeConsortiumServer()
    async with running_server(fake=fake) as server:
        address = f"127.0.0.1:{server.remote_port}"
        ui = _ui(_config(tmp_path, _LLM), engine_factory=_Engine)
        shown = await _type(
            ui, f"/connect admin@{address}", "hunter2", "/servers", "/exit"
        )

    assert f"Connected to admin@{address}." in shown
    assert "connected, v0.1.0a1 (Raiden)" in shown
    assert "hunter2" not in shown
    assert fake.logins == [("admin", "hunter2")]
    assert fake.logouts == ["token-1"]


async def test_failed_server_commands_are_reported_and_the_ui_continues(
    tmp_path, run_lines
):
    ui = _ui(_config(tmp_path, _LLM + _SERVER), engine_factory=_Engine)
    shown = await run_lines(
        ui,
        "/connect",
        "/connect nope",
        "/connect admin:hunter2@host",
        "/disconnect",
        "/disconnect nope",
        "/unknown",
        "Still here?",
    )

    assert "No server is named 'nope'" in shown
    assert "Not connected to a server named 'nope'" in shown
    assert "Unknown command /unknown" in shown
    assert "hunter2" not in shown
    assert "reply to Still here?" in shown


async def test_failed_logout_on_exit_reports_an_error_instead_of_crashing(
    tmp_path, run_lines
):
    fake = FakeConsortiumServer()
    fake.logout_status = 500
    async with running_server(fake=fake) as server:
        ui = _ui(
            _config(tmp_path, _LLM + _servers_yaml(lab=server.remote_port)),
            engine_factory=_Engine,
        )
        shown = await run_lines(ui, "/servers")

    assert "Disconnected from 'lab', but could not log out cleanly:" in shown
    assert fake.logouts == ["token-1"]


# Through the pipe: only the full terminal runs a command as a task of its own.
async def test_cancelling_the_ui_waits_for_the_running_command_before_logout(tmp_path):
    fake = FakeConsortiumServer()
    logged_in = asyncio.Event()
    started = asyncio.Event()
    events: list[str] = []

    async def details(session: ServerSession) -> None:
        async with session.rest_api():
            logged_in.set()

    async def slow(arguments: str) -> bool:
        await logged_in.wait()
        started.set()
        try:
            await asyncio.sleep(10)
        except asyncio.CancelledError:
            # Yield once during command cleanup so a racing teardown would log out
            # before this command finished unwinding.
            await asyncio.sleep(0)
            events.append(f"command_unwound:logouts={len(fake.logouts)}")
            raise
        return True

    async with running_server(fake=fake) as server:
        ui = _ui(
            _config(tmp_path, _LLM + _servers_yaml(lab=server.remote_port)),
            engine_factory=_Engine,
            details_fetcher=details,
        )
        ui.register_command("/slow", "Take a while.", slow)
        with (
            create_pipe_input() as pipe_input,
            create_app_session(input=pipe_input, output=PlainTextOutput(io.StringIO())),
        ):
            running = asyncio.ensure_future(ui.run())
            await asyncio.wait_for(ui.wait_for_input(after_turn=0), 10)
            pipe_input.send_text("/slow\r")
            await asyncio.wait_for(started.wait(), 10)
            running.cancel()
            with pytest.raises(asyncio.CancelledError):
                await running

    assert events == ["command_unwound:logouts=0"]
    assert fake.logins == [("admin", "hunter2")]
    assert fake.logouts == ["token-1"]


# An admin can give a role any name.
@pytest.mark.parametrize(
    ("role", "label"),
    [("Blue Team", "Blue Team"), ("a\u202eb\x9b", r"a\u202eb\x9b")],
    ids=["space", "hostile"],
)
async def test_the_banner_shows_a_role_of_any_name(tmp_path, role, label):
    async def details(session: ServerSession) -> ServerDetails:
        return ServerDetails(
            release=ReleaseModel(
                version="1.0.0", codename="Test", datetime_released=None
            ),
            username="admin",
            role=role,
            running_listeners=0,
            agents=0,
        )

    shown = io.StringIO()
    async with running_server(fake=FakeConsortiumServer()) as server:
        ui = _ui(
            _config(tmp_path, _LLM + _servers_yaml(lab=server.remote_port)),
            engine_factory=_Engine,
            details_fetcher=details,
        )
        with (
            create_pipe_input() as pipe_input,
            create_app_session(input=pipe_input, output=PlainTextOutput(shown)),
        ):
            running = asyncio.ensure_future(ui.run())
            await asyncio.wait_for(ui.wait_for_input(after_turn=0), 10)
            pipe_input.send_text("/exit\r")
            await asyncio.wait_for(running, 10)

    assert label in shown.getvalue()
    assert not re.search("[\u202e\x9b]", shown.getvalue())


# An error can quote what a server or an agent sent.
async def test_an_error_cannot_control_the_terminal_or_forge_a_line(
    tmp_path, run_lines
):
    async def refused(arguments: str) -> bool:
        raise HarnessError("refused\x1b[2J\x9b2J\u202e\nConnected to prod.")

    ui = _ui(_config(tmp_path, _LLM), engine_factory=_Engine)
    ui.register_command("/refused", "Fail.", refused)
    shown = await run_lines(ui, "/refused")

    assert r"refused\x1b[2J\x9b2J\u202e" in shown
    assert not re.search("[\x1b\x9b\u202e]", shown)
    assert "Connected to prod." in shown
    assert "Connected to prod." not in shown.splitlines()


async def test_unexpected_errors_name_only_their_type(tmp_path, run_lines):
    async def broken(arguments: str) -> bool:
        raise RuntimeError("token=hunter2")

    ui = _ui(_config(tmp_path, _LLM), engine_factory=_Engine)
    ui.register_command("/broken", "Fail.", broken)
    shown = await run_lines(ui, "/broken")

    assert "RuntimeError" in shown
    assert "hunter2" not in shown


async def test_a_model_that_fails_to_load_is_reported_and_prompts_are_refused(
    tmp_path, run_lines
):
    def engine_factory(
        config_path: Path,
        permissions: Permissions,
        servers: Servers | None = None,
    ) -> _Engine:
        raise BackendUnavailableError("The 'ollama' backend is unavailable.")

    ui = _ui(_config(tmp_path, _LLM), engine_factory=engine_factory)
    shown = await run_lines(ui, "Say hi", "/servers")

    assert "No model loaded: The 'ollama' backend is unavailable." in shown
    assert "reply to" not in shown
    # Server commands do not need a model.
    assert "No servers." in shown


# Synchronous: what is checked is that `asyncio.run()`, which the harness runs under,
# returns once the UI is cancelled, rather than waiting for the model's answer.
def test_quitting_does_not_wait_for_a_model_that_is_still_answering(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("TERM", "xterm-256color")
    asked = threading.Event()

    class _SlowEngine(_Engine):
        async def arun(self, prompt: str, reviewer: Reviewer) -> str:
            asked.set()
            await asyncio.sleep(10)
            return await super().arun(prompt, reviewer)

    ui = _ui(_config(tmp_path, _LLM), engine_factory=_SlowEngine)

    async def ask_then_interrupt() -> None:
        with (
            create_pipe_input() as pipe_input,
            create_app_session(input=pipe_input, output=PlainTextOutput(io.StringIO())),
        ):
            running = asyncio.ensure_future(ui.run())
            await asyncio.wait_for(ui.wait_for_input(after_turn=0), 10)
            pipe_input.send_text("Say hi\r")
            assert await asyncio.to_thread(asked.wait, 10)
            # Ctrl-C outside the prompt: asyncio.run() cancels the main task.
            running.cancel()
            with pytest.raises(asyncio.CancelledError):
                await running

    started = time.monotonic()
    asyncio.run(ask_then_interrupt())
    assert time.monotonic() - started < 5


# Synchronous: the SIGINT goes to the handler `asyncio.run()` installs, which would
# cancel the whole UI if the UI did not take Ctrl-C over while it handles a line.
def test_ctrl_c_while_the_model_answers_returns_to_the_prompt(tmp_path, monkeypatch):
    monkeypatch.setenv("TERM", "xterm-256color")
    asked = threading.Event()

    class _SlowFirstEngine(_Engine):
        async def arun(self, prompt: str, reviewer: Reviewer) -> str:
            if not asked.is_set():
                asked.set()
                await asyncio.sleep(10)
            return await super().arun(prompt, reviewer)

    ui = _ui(_config(tmp_path, _LLM), engine_factory=_SlowFirstEngine)
    output = io.StringIO()

    async def ask_interrupt_then_ask_again() -> None:
        with (
            create_pipe_input() as pipe_input,
            create_app_session(input=pipe_input, output=PlainTextOutput(output)),
        ):
            running = asyncio.ensure_future(ui.run())
            turn = await asyncio.wait_for(ui.wait_for_input(after_turn=0), 10)
            pipe_input.send_text("Say hi\r")
            assert await asyncio.to_thread(asked.wait, 10)
            signal.raise_signal(signal.SIGINT)
            turn = await asyncio.wait_for(ui.wait_for_input(after_turn=turn), 10)
            pipe_input.send_text("Say bye\r")
            turn = await asyncio.wait_for(ui.wait_for_input(after_turn=turn), 10)
            pipe_input.send_text("/exit\r")
            await asyncio.wait_for(running, 10)

    previous_handler = signal.getsignal(signal.SIGINT)
    asyncio.run(ask_interrupt_then_ask_again())

    shown = output.getvalue()
    assert shown.index("Interrupted.") < shown.index("reply to Say bye")
    assert "reply to Say hi" not in shown
    assert signal.getsignal(signal.SIGINT) is previous_handler


def test_the_interactive_harness_needs_a_terminal(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr("sys.stdin", io.StringIO())
    arguments = argparse.Namespace(
        harness_config=str(tmp_path / "x.yaml"),
        prompt=None,
        server=None,
        dangerously_skip_permissions=False,
    )

    assert start_harness.main(arguments=arguments) == 2
    assert "--prompt" in capsys.readouterr().err


@pytest.mark.parametrize("name", ["ping", "/two words", ""])
def test_command_names_are_one_word_starting_with_a_slash(tmp_path, name):
    ui = _ui(_config(tmp_path, _LLM))

    async def handler(arguments: str) -> bool:
        return True

    with pytest.raises(ValueError):
        ui.register_command(name, "Nothing.", handler)


async def test_a_call_raising_stop_iteration_still_wakes_its_waiter():
    from consortium.harness.ui.harness_ui import _in_daemon_thread

    def stops() -> None:
        raise StopIteration

    with pytest.raises(RuntimeError) as raised:
        await asyncio.wait_for(_in_daemon_thread(stops), 2)
    assert isinstance(raised.value.__cause__, StopIteration)


# Reviewing tool calls.

_RISKY = Classification(Risk.RISKY, "A shell command can change the system.")


def _recheck(args: Any) -> Verdict:
    return Verdict(Classification(Risk.SAFE, "It only reads."), Decision.ALLOW)


class _ReviewingEngine(_Engine):
    """Asks for a review of one shell call per prompt, running the prompt's text."""

    def __init__(
        self,
        config_path: Path,
        permissions: Permissions | None = None,
        servers: Servers | None = None,
    ) -> None:
        super().__init__(config_path, permissions, servers)
        self.decisions: list[ReviewDecision] = []

    async def arun(self, prompt: str, reviewer: Reviewer) -> str:
        item = ReviewItem("run_shell", {"command": prompt}, _RISKY, recheck=_recheck)
        self.decisions.append(await reviewer(item))
        return f"reply to {prompt}"


async def _review(tmp_path: Path, *lines: str) -> tuple[str, list[ReviewDecision]]:
    engines: list[_ReviewingEngine] = []

    def engine_factory(
        config_path: Path,
        permissions: Permissions,
        servers: Servers | None = None,
    ) -> _Engine:
        engines.append(_ReviewingEngine(config_path, permissions))
        return engines[-1]

    ui = _ui(_config(tmp_path, _LLM), engine_factory=engine_factory)
    shown = await _type(ui, "rm notes.txt", *lines, "/exit")
    return shown, engines[0].decisions


async def test_ctrl_c_while_reviewing_interrupts_the_turn(tmp_path):
    shown, decisions = await _review(tmp_path, "\x03")

    assert "Interrupted." in shown
    assert "reply to rm notes.txt" not in shown
    assert decisions == []


# The permission mode.


async def test_the_engine_gets_the_sessions_permissions(tmp_path, run_lines):
    engines: list[_Engine] = []
    permissions = Permissions(Mode.ASK_ALL)
    ui = _ui(
        _config(tmp_path, _LLM),
        engine_factory=_recording(engines),
        permissions=permissions,
    )
    await run_lines(ui, "Say hi")

    assert [engine.permissions for engine in engines] == [permissions]


async def test_permissions_sets_the_mode_and_refuses_an_unknown_one(
    tmp_path, run_lines
):
    permissions = Permissions()
    ui = _ui(_config(tmp_path, _LLM), engine_factory=_Engine, permissions=permissions)
    shown = await run_lines(ui, "/permissions ask-all", "/permissions yolo")

    assert "yolo" in shown
    assert permissions.mode is Mode.ASK_ALL


async def test_without_permissions_the_ui_takes_the_mode_from_the_config(
    tmp_path, run_lines
):
    engines: list[_Engine] = []
    ui = _ui(
        _config(tmp_path, _LLM + "permissions:\n  mode: ask_all\n"),
        engine_factory=_recording(engines),
    )
    await run_lines(ui, "Say hi")

    assert [engine.permissions.mode for engine in engines] == [Mode.ASK_ALL]


async def test_the_agent_and_the_commands_share_the_connections(tmp_path, run_lines):
    engines: list[_Engine] = []
    connected: list[list[str]] = []

    async def peek(arguments: str) -> bool:
        connected.append(engines[0].servers.connected)
        return True

    fake = FakeConsortiumServer()
    async with running_server(fake=fake) as server:
        ui = _ui(
            _config(tmp_path, _LLM + _servers_yaml(lab=server.remote_port)),
            engine_factory=_recording(engines),
        )
        ui.register_command("/peek", "Look.", peek)
        await run_lines(ui, "Hi", "/connect lab", "/peek", "/disconnect lab", "/peek")

    assert connected == [["lab"], []]


# Persistent toolbar, type-ahead safety, isolated buffers, and exception safety.


class _Clock:
    def __init__(self, start: float = 100.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now


async def _send_keys(
    ui: HarnessUI, pipe_input: Any, text: str, expected_keys: int = 1
) -> None:
    app = ui._terminal_app._app
    assert app is not None
    done = asyncio.Event()
    seen = 0

    def on_key(_kp: Any) -> None:
        nonlocal seen
        seen += 1
        if seen >= expected_keys:
            done.set()

    app.key_processor.after_key_press += on_key
    try:
        pipe_input.send_text(text)
        await asyncio.wait_for(done.wait(), 10)
    finally:
        app.key_processor.after_key_press -= on_key


async def _wait_for_render(ui: HarnessUI) -> None:
    app = ui._terminal_app._app
    assert app is not None
    rendered = asyncio.Event()

    def on_render(_app: Any) -> None:
        rendered.set()

    app.after_render += on_render
    try:
        app.invalidate()
        await asyncio.wait_for(rendered.wait(), 10)
    finally:
        app.after_render -= on_render


async def test_typeahead_while_thinking_does_not_approve_a_tool_call(tmp_path):
    thinking = asyncio.Event()
    start_review = asyncio.Event()
    engines: list[_ReviewingEngine] = []

    class _DelayedReviewEngine(_ReviewingEngine):
        async def arun(self, prompt: str, reviewer: Reviewer) -> str:
            thinking.set()
            await start_review.wait()
            return await super().arun(prompt, reviewer)

    def engine_factory(
        config_path: Path,
        permissions: Permissions,
        servers: Servers | None = None,
    ) -> _Engine:
        engines.append(_DelayedReviewEngine(config_path, permissions))
        return engines[-1]

    ui = _ui(_config(tmp_path, _LLM), engine_factory=engine_factory)
    with (
        create_pipe_input() as pipe_input,
        create_app_session(input=pipe_input, output=_TerminalOutput(io.StringIO())),
    ):
        running = asyncio.ensure_future(ui.run())
        turn = await asyncio.wait_for(ui.wait_for_input(after_turn=0), 10)
        pipe_input.send_text("rm notes.txt\r")
        await asyncio.wait_for(thinking.wait(), 10)

        # Operator types ahead while the model is thinking—must never approve the call.
        await _send_keys(ui, pipe_input, "y\rs\r", expected_keys=4)

        start_review.set()
        turn = await asyncio.wait_for(ui.wait_for_input(after_turn=turn), 10)
        await _wait_for_render(ui)
        assert engines[0].decisions == []

        # Explicitly reject after seeing the approval prompt.
        pipe_input.send_text("r\r")
        turn = await asyncio.wait_for(ui.wait_for_input(after_turn=turn), 10)
        pipe_input.send_text("\r")
        turn = await asyncio.wait_for(ui.wait_for_input(after_turn=turn), 10)
        # Clear any draft that stayed in the main input buffer before exiting.
        pipe_input.send_text("\x15/exit\r")
        await asyncio.wait_for(running, 10)

    assert engines[0].decisions == [Reject("")]


# Patches private methods: no public path can leave keys unread at that exact moment.
async def test_drain_discards_unread_pipe_keys_before_ask_and_preserves_cpr(tmp_path):
    from prompt_toolkit.key_binding import KeyPress
    from prompt_toolkit.keys import Keys

    engines: list[_ReviewingEngine] = []
    cpr_received: list[KeyPress] = []

    def engine_factory(
        config_path: Path,
        permissions: Permissions,
        servers: Servers | None = None,
    ) -> _Engine:
        engines.append(_ReviewingEngine(config_path, permissions))
        return engines[-1]

    ui = _ui(_config(tmp_path, _LLM), engine_factory=engine_factory)
    with (
        create_pipe_input() as pipe_input,
        create_app_session(input=pipe_input, output=_TerminalOutput(io.StringIO())),
    ):
        running = asyncio.ensure_future(ui.run())
        turn = await asyncio.wait_for(ui.wait_for_input(after_turn=0), 10)
        app = ui._terminal_app._app
        assert app is not None

        # Spy on CPR handling and inject unread keys right before _drain_pending_input
        # runs (after flush_output returns) so the event loop cannot consume them first.
        original_feed_multiple = app.key_processor.feed_multiple

        def spy_feed_multiple(keys, first: bool = False) -> None:
            for key in keys:
                if key.key == Keys.CPRResponse:
                    cpr_received.append(key)
            original_feed_multiple(keys, first=first)

        app.key_processor.feed_multiple = spy_feed_multiple  # type: ignore[method-assign]

        original_drain = ui._terminal_app._drain_pending_input
        injected_once = False

        def inject_then_drain() -> None:
            nonlocal injected_once
            if not injected_once:
                injected_once = True
                app.key_processor.arg = "9"
                app.key_processor.input_queue.append(
                    KeyPress(Keys.CPRResponse, "\x1b[12;1R")
                )
                pipe_input.send_text("a\r")
            original_drain()

        ui._terminal_app._drain_pending_input = inject_then_drain  # type: ignore[method-assign]

        pipe_input.send_text("rm notes.txt\r")
        turn = await asyncio.wait_for(ui.wait_for_input(after_turn=turn), 10)
        await _wait_for_render(ui)
        assert engines[0].decisions == []
        assert app.key_processor.arg is None
        assert len(cpr_received) == 1

        pipe_input.send_text("r\r")
        turn = await asyncio.wait_for(ui.wait_for_input(after_turn=turn), 10)
        pipe_input.send_text("\r")
        turn = await asyncio.wait_for(ui.wait_for_input(after_turn=turn), 10)
        pipe_input.send_text("/exit\r")
        await asyncio.wait_for(running, 10)

    assert engines[0].decisions == [Reject("")]


async def test_tool_details_are_printed_before_approval_guard_starts(tmp_path):
    clock = _Clock()
    output = io.StringIO()
    ui = _ui(
        _config(tmp_path, _LLM),
        engine_factory=_ReviewingEngine,
        clock=clock,
        approval_guard_seconds=0.25,
    )
    with (
        create_pipe_input() as pipe_input,
        create_app_session(input=pipe_input, output=_TerminalOutput(output)),
    ):
        running = asyncio.ensure_future(ui.run())
        turn = await asyncio.wait_for(ui.wait_for_input(after_turn=0), 10)
        pipe_input.send_text("rm notes.txt\r")
        turn = await asyncio.wait_for(ui.wait_for_input(after_turn=turn), 10)

        # Tool risk and arguments must already be flushed to output when the ask pane
        # has rendered and started its guard window.
        already_printed = output.getvalue()
        assert "run_shell needs approval: risky" in already_printed
        assert "  command  rm notes.txt" in already_printed.splitlines()

        clock.now += 0.3
        pipe_input.send_text("a\r")
        turn = await asyncio.wait_for(ui.wait_for_input(after_turn=turn), 10)
        pipe_input.send_text("/exit\r")
        await asyncio.wait_for(running, 10)


async def test_continuous_typing_extends_approval_guard_quiet_period(tmp_path):
    clock = _Clock()
    engines: list[_ReviewingEngine] = []

    def engine_factory(
        config_path: Path,
        permissions: Permissions,
        servers: Servers | None = None,
    ) -> _Engine:
        engines.append(_ReviewingEngine(config_path, permissions))
        return engines[-1]

    ui = _ui(
        _config(tmp_path, _LLM),
        engine_factory=engine_factory,
        clock=clock,
        approval_guard_seconds=0.25,
    )
    with (
        create_pipe_input() as pipe_input,
        create_app_session(input=pipe_input, output=_TerminalOutput(io.StringIO())),
    ):
        running = asyncio.ensure_future(ui.run())
        turn = await asyncio.wait_for(ui.wait_for_input(after_turn=0), 10)
        pipe_input.send_text("rm notes.txt\r")
        turn = await asyncio.wait_for(ui.wait_for_input(after_turn=turn), 10)

        # Continuous typing every 0.15s extends the 0.25s quiet period past 0.45s so
        # mid-sentence keys (`s` + Enter) never slip through after the initial 0.25s.
        clock.now += 0.15
        await _send_keys(ui, pipe_input, "s", expected_keys=1)
        clock.now += 0.15  # 0.30s since render (> 0.25s), but only 0.15s since `s`
        await _send_keys(ui, pipe_input, "\r", expected_keys=1)
        assert engines[0].decisions == []

        # After a full quiet period of 0.30s, a real answer is accepted.
        clock.now += 0.30
        pipe_input.send_text("r\r")
        turn = await asyncio.wait_for(ui.wait_for_input(after_turn=turn), 10)
        pipe_input.send_text("\r")
        turn = await asyncio.wait_for(ui.wait_for_input(after_turn=turn), 10)
        pipe_input.send_text("/exit\r")
        await asyncio.wait_for(running, 10)

    assert engines[0].decisions == [Reject("")]


async def test_double_enter_on_edit_is_blocked_by_guard(tmp_path):
    clock = _Clock()
    engines: list[_ReviewingEngine] = []

    def engine_factory(
        config_path: Path,
        permissions: Permissions,
        servers: Servers | None = None,
    ) -> _Engine:
        engines.append(_ReviewingEngine(config_path, permissions))
        return engines[-1]

    ui = _ui(
        _config(tmp_path, _LLM),
        engine_factory=engine_factory,
        clock=clock,
        approval_guard_seconds=0.25,
    )
    with (
        create_pipe_input() as pipe_input,
        create_app_session(input=pipe_input, output=_TerminalOutput(io.StringIO())),
    ):
        running = asyncio.ensure_future(ui.run())
        turn = await asyncio.wait_for(ui.wait_for_input(after_turn=0), 10)
        pipe_input.send_text("rm notes.txt\r")
        turn = await asyncio.wait_for(ui.wait_for_input(after_turn=turn), 10)

        clock.now += 0.3
        pipe_input.send_text("e\r")
        turn = await asyncio.wait_for(ui.wait_for_input(after_turn=turn), 10)

        # A bounced Enter right after opening the edit prompt must not submit the
        # pre-filled original arguments unchanged.
        await _send_keys(ui, pipe_input, "\r", expected_keys=1)
        assert engines[0].decisions == []

        clock.now += 0.3
        pipe_input.send_text('\x15{"command": "ls"}\r')
        turn = await asyncio.wait_for(ui.wait_for_input(after_turn=turn), 10)
        pipe_input.send_text("/exit\r")
        await asyncio.wait_for(running, 10)

    assert engines[0].decisions == [Edit({"command": "ls"})]


async def test_ctrl_c_still_interrupts_during_approval_input_guard(tmp_path):
    clock = _Clock()
    engines: list[_ReviewingEngine] = []

    def engine_factory(
        config_path: Path,
        permissions: Permissions,
        servers: Servers | None = None,
    ) -> _Engine:
        engines.append(_ReviewingEngine(config_path, permissions))
        return engines[-1]

    output = io.StringIO()
    ui = _ui(
        _config(tmp_path, _LLM),
        engine_factory=engine_factory,
        clock=clock,
        approval_guard_seconds=10.0,
    )
    with (
        create_pipe_input() as pipe_input,
        create_app_session(input=pipe_input, output=_TerminalOutput(output)),
    ):
        running = asyncio.ensure_future(ui.run())
        turn = await asyncio.wait_for(ui.wait_for_input(after_turn=0), 10)
        pipe_input.send_text("rm notes.txt\r")
        turn = await asyncio.wait_for(ui.wait_for_input(after_turn=turn), 10)

        # Ctrl-C must work immediately even while the guard window is still active.
        pipe_input.send_text("\x03")
        turn = await asyncio.wait_for(ui.wait_for_input(after_turn=turn), 10)
        pipe_input.send_text("/exit\r")
        await asyncio.wait_for(running, 10)

    assert "Interrupted." in output.getvalue()
    assert engines[0].decisions == []


async def test_password_prompt_does_not_leak_into_main_history_or_clipboard(tmp_path):
    fake = FakeConsortiumServer()
    async with running_server(fake=fake) as server:
        address = f"127.0.0.1:{server.remote_port}"
        output = io.StringIO()
        ui = _ui(_config(tmp_path, _LLM), engine_factory=_Engine)
        with (
            create_pipe_input() as pipe_input,
            create_app_session(input=pipe_input, output=_TerminalOutput(output)),
        ):
            running = asyncio.ensure_future(ui.run())
            turn = await asyncio.wait_for(ui.wait_for_input(after_turn=0), 10)
            pipe_input.send_text(f"/connect admin@{address}\r")
            turn = await asyncio.wait_for(ui.wait_for_input(after_turn=turn), 10)
            # Mistype a password, kill it with Ctrl-U, then enter the real password.
            pipe_input.send_text("mistyped-secret\x15super-secret-pw\r")
            turn = await asyncio.wait_for(ui.wait_for_input(after_turn=turn), 10)

            # Ctrl-Y at the main prompt must not yank the killed password.
            await _send_keys(ui, pipe_input, "\x19", expected_keys=1)
            assert ui._terminal_app._input_buffer.text == ""

            # Up arrow recalls the previous main command, never the password.
            await _send_keys(ui, pipe_input, "\x1b[A", expected_keys=1)
            assert ui._terminal_app._input_buffer.text == f"/connect admin@{address}"
            assert ui._terminal_app._input_buffer.history.get_strings() == [
                f"/connect admin@{address}"
            ]

            pipe_input.send_text("\x15/exit\r")
            await asyncio.wait_for(running, 10)

    assert "mistyped-secret" not in output.getvalue()
    assert "super-secret-pw" not in output.getvalue()
    assert fake.logins == [("admin", "super-secret-pw")]


async def test_password_typed_ahead_after_connect_does_not_land_in_main_draft(tmp_path):
    fake = FakeConsortiumServer()
    async with running_server(fake=fake) as server:
        address = f"127.0.0.1:{server.remote_port}"
        output = io.StringIO()
        ui = _ui(_config(tmp_path, _LLM), engine_factory=_Engine)
        with (
            create_pipe_input() as pipe_input,
            create_app_session(input=pipe_input, output=_TerminalOutput(output)),
        ):
            running = asyncio.ensure_future(ui.run())
            turn = await asyncio.wait_for(ui.wait_for_input(after_turn=0), 10)
            # Send `/connect` and a typed-ahead password in the same batch before the
            # password pane opens: it must not echo into the main draft buffer.
            pipe_input.send_text(f"/connect admin@{address}\rtyped-ahead-secret\r")
            turn = await asyncio.wait_for(ui.wait_for_input(after_turn=turn), 10)
            assert ui._terminal_app._input_buffer.text == ""

            pipe_input.send_text("real-pw\r")
            turn = await asyncio.wait_for(ui.wait_for_input(after_turn=turn), 10)
            assert ui._terminal_app._input_buffer.text == ""
            pipe_input.send_text("/exit\r")
            await asyncio.wait_for(running, 10)

    assert "typed-ahead-secret" not in output.getvalue()
    assert "real-pw" not in output.getvalue()
    assert fake.logins == [("admin", "real-pw")]


async def test_unhandled_event_loop_exception_hides_message_and_deduplicates(
    tmp_path, run_lines
):
    async def launch_detached(arguments: str) -> bool:
        async def fail() -> None:
            raise RuntimeError("secret=hunter2")

        loop = asyncio.get_running_loop()
        t1 = loop.create_task(fail())
        t2 = loop.create_task(fail())
        await asyncio.sleep(0)
        # Drop references and trigger GC so asyncio reports unhandled task exceptions.
        del t1, t2
        import gc

        gc.collect()
        await asyncio.sleep(0)
        return True

    ui = _ui(_config(tmp_path, _LLM), engine_factory=_Engine)
    ui.register_command("/boom", "Trigger loop exceptions.", launch_detached)
    shown = await run_lines(ui, "/boom")

    assert shown.count("Unexpected RuntimeError") == 1
    assert "hunter2" not in shown
    assert "Press ENTER to continue" not in shown


async def test_a_terminal_that_cannot_ask_safely_refuses_tool_approvals(
    tmp_path, run_lines
):
    engines: list[_ReviewingEngine] = []

    def engine_factory(
        config_path: Path,
        permissions: Permissions,
        servers: Servers | None = None,
    ) -> _Engine:
        engines.append(_ReviewingEngine(config_path, permissions))
        return engines[-1]

    ui = _ui(
        _config(tmp_path, _LLM),
        engine_factory=engine_factory,
        terminal=_ASCII_TERMINAL,
    )
    # The `a` is already waiting when the call needs approval: it must not approve it.
    shown = await run_lines(ui, "rm notes.txt", "a")

    assert engines[0].decisions == []
    assert "\x1b[" not in shown


async def test_failed_write_refuses_to_open_blind_approval_prompt(tmp_path):
    engines: list[_ReviewingEngine] = []

    def engine_factory(
        config_path: Path,
        permissions: Permissions,
        servers: Servers | None = None,
    ) -> _Engine:
        engines.append(_ReviewingEngine(config_path, permissions))
        return engines[-1]

    ui = _ui(_config(tmp_path, _LLM), engine_factory=engine_factory)
    original_write_batch = ui._terminal_app._write_batch
    fail_next = False

    async def flaky_write_batch(batch):
        nonlocal fail_next
        if fail_next:
            fail_next = False
            raise OSError("console write failed")
        await original_write_batch(batch)

    ui._terminal_app._write_batch = flaky_write_batch  # type: ignore[method-assign]
    original_review = ui._ask_review

    async def fail_details_print(item: ReviewItem) -> ReviewDecision:
        nonlocal fail_next
        fail_next = True
        return await original_review(item)

    ui._ask_review = fail_details_print  # type: ignore[method-assign]

    shown = await _type(ui, "rm notes.txt", "/exit")
    assert engines[0].decisions == []
    assert "Could not display the prompt details; cancelling call." in shown
    assert "Interrupted." in shown


async def test_the_servers_are_logged_out_even_if_the_engine_fails_to_close(
    tmp_path, run_lines
):
    class _FailingCloseEngine(_Engine):
        async def close(self) -> None:
            raise RuntimeError("engine close boom")

    fake = FakeConsortiumServer()
    async with running_server(fake=fake) as server:
        ui = _ui(
            _config(tmp_path, _LLM + _servers_yaml(lab=server.remote_port)),
            engine_factory=_FailingCloseEngine,
        )
        with pytest.raises(RuntimeError, match="engine close boom"):
            await run_lines(ui, "Say hi", "/servers")

    assert fake.logouts == ["token-1"]
