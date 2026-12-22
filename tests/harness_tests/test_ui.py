import argparse
import asyncio
import io
import signal
import threading
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest
from prompt_toolkit.application import create_app_session
from prompt_toolkit.completion import CompleteEvent
from prompt_toolkit.document import Document
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output.plain_text import PlainTextOutput

from consortium.api.models.server_models import ReleaseModel
from consortium.harness import start_harness
from consortium.harness.exceptions import (
    BackendUnavailableError,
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
    Approve,
    Edit,
    Reject,
    ReviewDecision,
    Reviewer,
    ReviewItem,
)
from consortium.harness.servers import Servers
from consortium.harness.session import ServerDetails, ServerSession
from consortium.harness.ui.banner import RELEASE_JSON_FILE, load_release
from consortium.harness.ui.harness_ui import HarnessUI
from consortium.harness.ui.terminal import TerminalSupport
from tests.harness_tests.fakes import FakeConsortiumServer, running_server

pytestmark = pytest.mark.anyio


# Under TERM=dumb the UI switches to a plain line-oriented fallback without the live
# banner or status bar, so these tests declare an interactive terminal by default.
@pytest.fixture(autouse=True)
def _capable_terminal(monkeypatch):
    monkeypatch.setenv("TERM", "xterm-256color")


# The UI is driven through a pipe, as a user typing, and checked on the text it writes.
# A plain-text output keeps the text but not the cursor movements, so a redrawn prompt
# can appear more than once.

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


# Output that sets an event once the given text has been written.
class _WatchedOutput(io.StringIO):
    def __init__(self, text: str, written: threading.Event | asyncio.Event) -> None:
        super().__init__()
        self._text = text
        self._written = written

    def write(self, data: str) -> int:
        count = super().write(data)
        if self._text in self.getvalue():
            self._written.set()
        return count


class _TerminalOutput(PlainTextOutput):
    """Plain-text test output that starts a new line when the UI erases itself.

    Real terminals return to column 0 in ``Renderer.erase()`` before
    ``run_in_terminal()`` writes scrollback. ``PlainTextOutput`` ignores
    ``cursor_backward`` and ``erase_down``, which would otherwise leave its
    ``cursor_forward`` spaces glued to the start of the printed line.
    """

    def erase_down(self) -> None:
        self._buffer.append("\n")


async def _type(ui: HarnessUI, *lines: str, output: io.StringIO | None = None) -> str:
    output = io.StringIO() if output is None else output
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


async def test_shows_the_banner_then_answers_prompts_with_the_loaded_model(tmp_path):
    engines: list[_Engine] = []

    def engine_factory(
        config_path: Path,
        permissions: Permissions,
        servers: Servers | None = None,
    ) -> _Engine:
        engines.append(_Engine(config_path, permissions))
        return engines[-1]

    ui = _ui(_config(tmp_path, _LLM), engine_factory=engine_factory)
    shown = await _type(ui, "Say hi", "/exit")

    assert shown.index("Type /help for commands.") < shown.index("reply to Say hi")
    assert [engine.prompts for engine in engines] == [["Say hi"]]


async def test_a_spinner_and_timer_show_while_the_model_answers(tmp_path):
    class _SlowEngine(_Engine):
        async def arun(self, prompt: str, reviewer: Reviewer) -> str:
            await asyncio.sleep(0.3)
            return await super().arun(prompt, reviewer)

    ui = _ui(_config(tmp_path, _LLM), engine_factory=_SlowEngine)
    shown = await _type(ui, "Say hi", "/exit")

    assert shown.index("Thinking… 0s · Ctrl-C to interrupt") < shown.index(
        "reply to Say hi"
    )


async def test_a_summarized_conversation_is_mentioned(tmp_path):
    class _SummarizingEngine(_Engine):
        async def arun(self, prompt: str, reviewer: Reviewer) -> str:
            self.summarized = prompt == "long"
            return await super().arun(prompt, reviewer)

    ui = _ui(_config(tmp_path, _LLM), engine_factory=_SummarizingEngine)
    shown = await _type(ui, "short", "long", "/exit")

    assert _printed(shown, "The conversation grew long") == 1
    assert shown.index("reply to short") < shown.index("The conversation grew long")
    assert shown.index("The conversation grew long") < shown.index("reply to long")


async def test_clear_starts_a_new_conversation(tmp_path):
    engines: list[_Engine] = []

    def engine_factory(
        config_path: Path,
        permissions: Permissions,
        servers: Servers | None = None,
    ) -> _Engine:
        engines.append(_Engine(config_path, permissions))
        return engines[-1]

    ui = _ui(_config(tmp_path, _LLM), engine_factory=engine_factory)
    shown = await _type(ui, "Say hi", "/clear", "/exit")

    assert shown.index("reply to Say hi") < shown.index("Conversation cleared.")
    assert [engine.resets for engine in engines] == [1]


async def test_a_prompt_typed_while_the_model_loads_waits_for_it(tmp_path):
    waiting = threading.Event()

    # The model finishes loading only once the UI says it is waiting for it.
    def engine_factory(
        config_path: Path,
        permissions: Permissions,
        servers: Servers | None = None,
    ) -> _Engine:
        assert waiting.wait(10)
        return _Engine(config_path, permissions)

    ui = _ui(_config(tmp_path, _LLM), engine_factory=engine_factory)
    shown = await _type(
        ui,
        "Say hi",
        "/exit",
        output=_WatchedOutput("Waiting for the model to load", waiting),
    )

    assert "Loading ollama:llama3.2" in shown  # the status bar while loading
    assert shown.index("Waiting for the model to load") < shown.index("reply to Say hi")


async def test_servers_shows_each_server_and_whether_it_is_connected(tmp_path):
    fake = FakeConsortiumServer()
    async with running_server(fake=fake) as server:
        port = server.remote_port
        ui = _ui(
            _config(tmp_path, _LLM + _servers_yaml(lab=port, prod=9999)),
            engine_factory=_Engine,
        )
        shown = await _type(ui, "/servers", "/exit")

    assert f"lab   admin@127.0.0.1:{port}  connected, v0.1.0a1 (Raiden)" in shown
    assert "prod  admin@127.0.0.1:9999  not connected" in shown
    assert "hunter2" not in shown
    assert fake.logouts == ["token-1"]


async def test_servers_without_any_says_how_to_add_one(tmp_path):
    ui = _ui(_config(tmp_path, _LLM), engine_factory=_Engine)
    shown = await _type(ui, "/servers", "/exit")

    assert "Add them under 'servers' in the harness config" in shown


async def test_connects_and_disconnects_by_name_and_logs_out_of_the_rest(tmp_path):
    lab, prod = FakeConsortiumServer(), FakeConsortiumServer()
    async with running_server(fake=lab) as first, running_server(fake=prod) as second:
        servers = _servers_yaml(lab=first.remote_port, prod=second.remote_port)
        ui = HarnessUI(
            config_path=_config(tmp_path, _LLM + servers),
            engine_factory=_Engine,
            terminal=_UNICODE_TERMINAL,
        )
        shown = await _type(
            ui, "/servers", "/connect prod", "/disconnect lab", "/servers", "/exit"
        )

    assert shown.index("Connected to prod.") < shown.index("Disconnected from lab.")
    assert len(lab.logins) == len(prod.logins) == 1
    assert lab.logouts == prod.logouts == ["token-1"]


async def test_the_status_bar_names_the_connected_servers(tmp_path):
    fake = FakeConsortiumServer()
    both = asyncio.Event()
    output = _WatchedOutput("lab, prod", both)
    async with running_server(fake=fake) as server:
        port = server.remote_port
        ui = _ui(
            _config(tmp_path, _LLM + _servers_yaml(lab=port, prod=port)),
            engine_factory=_Engine,
        )
        with (
            create_pipe_input() as pipe_input,
            create_app_session(input=pipe_input, output=PlainTextOutput(output)),
        ):
            running = asyncio.ensure_future(ui.run())
            turn = await asyncio.wait_for(ui.wait_for_input(after_turn=0), 10)
            pipe_input.send_text("/connect lab\r")
            turn = await asyncio.wait_for(ui.wait_for_input(after_turn=turn), 10)
            pipe_input.send_text("/connect prod\r")
            await asyncio.wait_for(both.wait(), 10)
            turn = await asyncio.wait_for(ui.wait_for_input(after_turn=turn), 10)
            pipe_input.send_text("/exit\r")
            await asyncio.wait_for(running, 10)

    assert "no server" in output.getvalue()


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


async def test_failed_server_commands_are_reported_and_the_ui_continues(tmp_path):
    ui = _ui(_config(tmp_path, _LLM + _SERVER), engine_factory=_Engine)
    shown = await _type(
        ui,
        "/connect",
        "/connect nope",
        "/connect admin:hunter2@host",
        "/disconnect",
        "/disconnect nope",
        "Still here?",
        "/exit",
    )

    assert "Which server? Use /connect" in shown
    assert "No server is named 'nope'. Known servers: lab." in shown
    assert "Leave the password out" in shown
    assert "Which server? Use /disconnect" in shown
    assert "Not connected to a server named 'nope'." in shown
    assert "reply to Still here?" in shown


async def test_failed_logout_on_exit_reports_an_error_instead_of_crashing(tmp_path):
    fake = FakeConsortiumServer()
    fake.logout_status = 500
    async with running_server(fake=fake) as server:
        ui = _ui(
            _config(tmp_path, _LLM + _servers_yaml(lab=server.remote_port)),
            engine_factory=_Engine,
        )
        shown = await _type(ui, "/servers", "/exit")

    assert "Disconnected from 'lab', but could not log out cleanly:" in shown
    assert fake.logouts == ["token-1"]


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


async def test_unexpected_errors_name_only_their_type(tmp_path):
    async def broken(arguments: str) -> bool:
        raise RuntimeError("token=hunter2")

    ui = _ui(_config(tmp_path, _LLM), engine_factory=_Engine)
    ui.register_command("/broken", "Fail.", broken)
    shown = await _type(ui, "/broken", "/exit")

    assert "Unexpected RuntimeError." in shown
    assert "hunter2" not in shown


async def test_a_model_that_fails_to_load_is_reported_and_prompts_are_refused(
    tmp_path,
):
    def engine_factory(
        config_path: Path,
        permissions: Permissions,
        servers: Servers | None = None,
    ) -> _Engine:
        raise BackendUnavailableError("The 'ollama' backend is unavailable.")

    ui = _ui(_config(tmp_path, _LLM), engine_factory=engine_factory)
    shown = await _type(ui, "Say hi", "/servers", "/exit")

    assert "No model loaded: The 'ollama' backend is unavailable." in shown
    assert "reply to" not in shown
    # Server commands do not need a model.
    assert "No servers." in shown


def _printed(shown: str, text: str) -> int:
    """How many lines start with `text`: printed output, not the status bar's mark."""
    return sum(line.startswith(text) for line in shown.splitlines())


@pytest.mark.parametrize("load_first", [True, False])
async def test_each_prompt_for_a_model_that_failed_reports_it_once(
    tmp_path, load_first
):
    # The model fails either before the first line, or while that line waits for it.
    release = threading.Event()

    def engine_factory(
        config_path: Path,
        permissions: Permissions,
        servers: Servers | None = None,
    ) -> _Engine:
        assert release.wait(10)
        raise BackendUnavailableError("The 'ollama' backend is unavailable.")

    ui = _ui(_config(tmp_path, _LLM), engine_factory=engine_factory)
    if load_first:
        release.set()
    else:
        threading.Timer(0.5, release.set).start()
    shown = await _type(ui, "help", "test", "/exit")

    assert _printed(shown, "No model loaded: The 'ollama' backend") == 2


async def test_a_model_failure_is_reported_once_when_the_first_line_is_a_command(
    tmp_path,
):
    def engine_factory(
        config_path: Path,
        permissions: Permissions,
        servers: Servers | None = None,
    ) -> _Engine:
        raise BackendUnavailableError("The 'ollama' backend is unavailable.")

    ui = _ui(_config(tmp_path, _LLM), engine_factory=engine_factory)
    shown = await _type(ui, "/help", "/exit")

    assert _printed(shown, "No model loaded: The 'ollama' backend") == 1


@pytest.mark.parametrize("quit_with", ["/exit\r", "\x04"])  # /exit or Ctrl-D
async def test_quitting_does_not_report_a_model_failure(tmp_path, quit_with):
    def engine_factory(
        config_path: Path,
        permissions: Permissions,
        servers: Servers | None = None,
    ) -> _Engine:
        raise BackendUnavailableError("The 'ollama' backend is unavailable.")

    failed = asyncio.Event()
    output = _WatchedOutput("No model loaded", failed)  # in the status bar
    with (
        create_pipe_input() as pipe_input,
        create_app_session(input=pipe_input, output=PlainTextOutput(output)),
    ):
        ui = _ui(_config(tmp_path, _LLM), engine_factory=engine_factory)
        running = asyncio.ensure_future(ui.run())
        # Quit only once the status bar shows the failure.
        await asyncio.wait_for(failed.wait(), 10)
        pipe_input.send_text(quit_with)
        await asyncio.wait_for(running, 10)

    assert _printed(output.getvalue(), "No model loaded") == 0


async def test_an_unreadable_config_is_reported_in_the_status_bar(tmp_path):
    ui = _ui(
        tmp_path / "missing.yaml",
        engine_factory=_Engine,
    )
    shown = await _type(ui, "/exit")

    assert "✗ No model loaded: Cannot read config file" in shown


async def test_a_terminal_without_unicode_is_shown_only_ascii(tmp_path):
    ui = _ui(
        tmp_path / "missing.yaml",
        engine_factory=_Engine,
        terminal=_ASCII_TERMINAL,
    )
    shown = await _type(ui, "/help", "/servers", "/exit")

    assert shown.isascii()
    assert "x No model loaded: Cannot read config file" in shown
    assert "\n> " in shown


async def test_help_lists_the_commands_and_unknown_commands_are_refused(tmp_path):
    ui = _ui(_config(tmp_path, _LLM), engine_factory=_Engine)
    shown = await _type(ui, "/help", "/nope", "/exit")

    for command in ("/help", "/servers", "/connect", "/disconnect", "/clear", "/exit"):
        assert command in shown
    assert "Unknown command /nope." in shown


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
        permission_mode="ask_risky",
        dangerously_skip_permissions=False,
    )

    assert start_harness.main(arguments=arguments) == 2
    assert "--prompt" in capsys.readouterr().err


async def test_ctrl_d_quits(tmp_path):
    ui = _ui(_config(tmp_path, _LLM), engine_factory=_Engine)

    shown = await _type(ui, "\x04")

    assert "Type /help for commands." in shown


_RELEASE = ReleaseModel(version="9.9.9", codename="Testing", datetime_released=None)


async def test_the_banner_shows_the_connected_server_details(tmp_path):
    asked: list[ServerSession] = []

    async def details(session: ServerSession) -> ServerDetails:
        asked.append(session)
        return ServerDetails(
            release=_RELEASE,
            username="admin",
            role="ADMIN",
            running_listeners=2,
            agents=5,
        )

    ui = _ui(
        _config(tmp_path, _LLM + _SERVER),
        engine_factory=_Engine,
        details_fetcher=details,
    )
    shown = await _type(ui, "/exit")

    assert "[Ad astra!]" in shown
    assert "Server Release     : v9.9.9 (Testing)" in shown
    assert "Connection Status  : Connected as 'admin' (ADMIN)" in shown
    assert "Server Information : 2 active listener(s) | 5 online agent(s)" in shown
    assert [session.server.username for session in asked] == ["admin"]
    # The banner comes first, then the hint.
    assert shown.index("[Ad astra!]") < shown.index("Type /help for commands.")


def test_banner_release_json_file_exists_and_loads():
    assert RELEASE_JSON_FILE.is_file()
    release = load_release()
    assert release is not None
    assert release.version


async def test_without_a_server_the_banner_shows_it_disconnected(tmp_path):
    ui = _ui(_config(tmp_path, _LLM), engine_factory=_Engine)
    shown = await _type(ui, "/exit")

    assert "Connection Status  : Disconnected" in shown
    assert "Server Information : N/A active listener(s)" in shown
    assert "Harness Release    : v" in shown


async def test_a_failing_details_fetcher_shows_the_server_disconnected(tmp_path):
    async def details(session: ServerSession) -> ServerDetails:
        raise RuntimeError("token=hunter2")

    ui = _ui(
        _config(tmp_path, _LLM + _SERVER),
        engine_factory=_Engine,
        details_fetcher=details,
    )
    shown = await _type(ui, "/exit")

    assert "Connection Status  : Disconnected" in shown
    assert "hunter2" not in shown


async def test_the_banner_fills_in_the_server_details_once_they_arrive(tmp_path):
    connecting = asyncio.Event()
    output = _WatchedOutput("Connecting…", connecting)
    with (
        create_pipe_input() as pipe_input,
        create_app_session(input=pipe_input, output=PlainTextOutput(output)),
    ):
        # The details arrive only once the banner has said it is connecting.
        async def details(session: ServerSession) -> ServerDetails:
            await connecting.wait()
            asyncio.get_running_loop().call_later(0.3, pipe_input.send_text, "/exit\r")
            return ServerDetails(
                release=_RELEASE,
                username="admin",
                role="ADMIN",
                running_listeners=0,
                agents=0,
            )

        ui = _ui(
            _config(tmp_path, _LLM + _SERVER),
            engine_factory=_Engine,
            details_fetcher=details,
        )
        await asyncio.wait_for(ui.run(), 10)
    shown = output.getvalue()

    assert shown.index("Connecting…") < shown.index("Connected as 'admin'")


async def test_the_banner_is_shown_above_the_first_prompt_only(tmp_path):
    ui = _ui(_config(tmp_path, _LLM), engine_factory=_Engine)
    shown = await _type(ui, "/help", "/exit")

    before_help, after_help = shown.split("Anything else is sent to the model.")
    assert "[Ad astra!]" in before_help
    assert "[Ad astra!]" not in after_help


def _completions(ui: HarnessUI, text: str) -> dict[str, str]:
    return {
        completion.text: completion.display_meta_text
        for completion in ui.completer.get_completions(
            Document(text), CompleteEvent(text_inserted=True)
        )
    }


def test_slash_commands_complete_with_their_descriptions(tmp_path):
    ui = _ui(_config(tmp_path, _LLM))

    assert set(_completions(ui, "/")) == {
        "/help",
        "/servers",
        "/connect",
        "/disconnect",
        "/clear",
        "/jobs",
        "/permissions",
        "/exit",
    }
    assert _completions(ui, "/se") == {
        "/servers": "Show the Consortium servers, and which are connected."
    }
    assert _completions(ui, "/nothing") == {}
    # Only the command name completes: not plain prompts or a command's arguments.
    assert _completions(ui, "hello /") == {}
    assert _completions(ui, "/connect ") == {}


async def test_a_registered_command_is_completed_listed_and_run(tmp_path):
    ran: list[str] = []

    async def ping(arguments: str) -> bool:
        ran.append(arguments)
        return True

    ui = _ui(_config(tmp_path, _LLM), engine_factory=_Engine)
    ui.register_command("/ping", "Answer pong.", ping)

    assert _completions(ui, "/pi") == {"/ping": "Answer pong."}
    shown = await _type(ui, "/help", "/ping a b", "/exit")
    assert "Answer pong." in shown
    assert ran == ["a b"]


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
    if args.get("command") == "rm -rf /":
        return Verdict(
            Classification(Risk.FORBIDDEN, "It would destroy the system."),
            Decision.DENY,
        )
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


async def test_a_call_that_needs_approval_shows_its_risk_and_arguments(tmp_path):
    shown, decisions = await _review(tmp_path, "a")

    assert "run_shell needs approval: risky" in shown
    assert "A shell command can change the system." in shown
    assert "  command  rm notes.txt" in shown.splitlines()
    assert "[a]pprove, approve for the [s]ession, [e]dit or [r]eject?" in shown
    assert decisions == [Approve()]
    assert shown.index("needs approval") < shown.index("reply to rm notes.txt")


@pytest.mark.parametrize(
    ("answers", "decision"),
    [
        (["yes"], Approve()),
        (["s"], Approve(for_session=True)),
        (["r", "Not today."], Reject("Not today.")),
        (["reject", ""], Reject("")),
    ],
)
async def test_the_reviewer_answers_a_call(tmp_path, answers, decision):
    shown, decisions = await _review(tmp_path, *answers)
    assert decisions == [decision]


async def test_an_unknown_answer_is_asked_again(tmp_path):
    shown, decisions = await _review(tmp_path, "maybe", "a")
    assert "Answer a, s, e or r." in shown
    assert decisions == [Approve()]


# Ctrl-U clears the arguments the edit prompt starts with.
_CLEAR = "\x15"


async def test_the_reviewer_edits_a_call(tmp_path):
    shown, decisions = await _review(tmp_path, "e", _CLEAR + '{"command": "ls"}')

    assert decisions == [Edit({"command": "ls"})]
    assert "Edited call: safe. It only reads." in shown


async def test_an_edit_into_a_forbidden_call_is_refused_and_asked_again(tmp_path):
    shown, decisions = await _review(
        tmp_path, "e", _CLEAR + '{"command": "rm -rf /"}', "r", ""
    )

    assert "Still refused: It would destroy the system." in shown
    assert decisions == [Reject("")]


@pytest.mark.parametrize(
    ("edited", "error"),
    [
        ("not json", "That is not valid JSON."),
        ('["ls"]', "The arguments must be a JSON object."),
    ],
)
async def test_an_edit_that_is_not_arguments_is_asked_again(tmp_path, edited, error):
    shown, decisions = await _review(tmp_path, "e", _CLEAR + edited, "a")

    assert error in shown
    assert decisions == [Approve()]


async def test_ctrl_c_while_reviewing_interrupts_the_turn(tmp_path):
    shown, decisions = await _review(tmp_path, "\x03")

    assert "Interrupted." in shown
    assert "reply to rm notes.txt" not in shown
    assert decisions == []


# The permission mode.


async def test_the_engine_gets_the_sessions_permissions(tmp_path):
    engines: list[_Engine] = []

    def engine_factory(
        config_path: Path,
        permissions: Permissions,
        servers: Servers | None = None,
    ) -> _Engine:
        engines.append(_Engine(config_path, permissions))
        return engines[-1]

    permissions = Permissions(Mode.ASK_ALL)
    ui = _ui(
        _config(tmp_path, _LLM), engine_factory=engine_factory, permissions=permissions
    )
    shown = await _type(ui, "Say hi", "/exit")

    assert [engine.permissions for engine in engines] == [permissions]
    assert "ask_all" in shown  # the status bar


async def test_permissions_shows_and_sets_the_mode(tmp_path):
    permissions = Permissions()
    ui = _ui(_config(tmp_path, _LLM), engine_factory=_Engine, permissions=permissions)

    shown = await _type(
        ui, "/permissions", "/permissions ask-all", "/permissions yolo", "/exit"
    )

    assert "Permission mode ask_risky: ask before risky calls." in shown
    assert "Permission mode ask_all: ask before every call." in shown
    assert (
        "Unknown permission mode yolo. Use one of: allow_all, ask_risky, ask_all."
        in shown
    )
    assert permissions.mode is Mode.ASK_ALL


async def test_without_permissions_the_ui_takes_the_mode_from_the_config(tmp_path):
    engines: list[_Engine] = []

    def engine_factory(
        config_path: Path,
        permissions: Permissions,
        servers: Servers | None = None,
    ) -> _Engine:
        engines.append(_Engine(config_path, permissions))
        return engines[-1]

    ui = _ui(
        _config(tmp_path, _LLM + "permissions:\n  mode: ask_all\n"),
        engine_factory=engine_factory,
    )
    shown = await _type(ui, "Say hi", "/exit")

    assert [engine.permissions.mode for engine in engines] == [Mode.ASK_ALL]
    assert "ask_all" in shown  # the status bar


async def test_skipped_permissions_are_shown_in_the_banner_and_status_bar(tmp_path):
    ui = _ui(
        _config(tmp_path, _LLM),
        engine_factory=_Engine,
        permissions=Permissions(bypass=True),
    )

    shown = await _type(ui, "/permissions", "/exit")

    warning = "--dangerously-skip-permissions: every tool call runs without asking"
    assert shown.index(warning) < shown.index("Type /help for commands.")
    assert _printed(shown, warning) >= 1  # /permissions repeats it
    assert "permissions skipped" in shown


async def test_the_agent_and_the_commands_share_the_connections(tmp_path):
    engines: list[_Engine] = []

    def engine_factory(
        config_path: Path,
        permissions: Permissions,
        servers: Servers | None = None,
    ) -> _Engine:
        engines.append(_Engine(config_path, permissions, servers))
        return engines[-1]

    connected: list[list[str]] = []

    async def peek(arguments: str) -> bool:
        connected.append(engines[0].servers.connected)
        return True

    fake = FakeConsortiumServer()
    async with running_server(fake=fake) as server:
        ui = _ui(
            _config(tmp_path, _LLM + _servers_yaml(lab=server.remote_port)),
            engine_factory=engine_factory,
        )
        ui.register_command("/peek", "Look.", peek)
        await _type(
            ui, "Hi", "/connect lab", "/peek", "/disconnect lab", "/peek", "/exit"
        )

    assert connected == [["lab"], []]


# Persistent toolbar, type-ahead safety, isolated buffers, and exception safety.


class _Clock:
    def __init__(self, start: float = 100.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now


def _screen_text(ui: HarnessUI) -> str:
    app = ui._terminal_app._app
    assert app is not None
    screen = app.renderer.last_rendered_screen
    assert screen is not None
    lines = []
    for y in range(screen.height):
        row = screen.data_buffer[y]
        if not row:
            lines.append("")
            continue
        max_x = max(row)
        lines.append("".join(row[x].char for x in range(max_x + 1)))
    return "\n".join(lines)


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


async def test_status_bar_stays_visible_while_the_model_is_thinking(tmp_path):
    thinking = asyncio.Event()
    finish = asyncio.Event()

    class _PausingEngine(_Engine):
        async def arun(self, prompt: str, reviewer: Reviewer) -> str:
            thinking.set()
            await finish.wait()
            return await super().arun(prompt, reviewer)

    output = io.StringIO()
    ui = _ui(_config(tmp_path, _LLM), engine_factory=_PausingEngine)
    with (
        create_pipe_input() as pipe_input,
        create_app_session(input=pipe_input, output=_TerminalOutput(output)),
    ):
        running = asyncio.ensure_future(ui.run())
        turn = await asyncio.wait_for(ui.wait_for_input(after_turn=0), 10)
        pipe_input.send_text("Say hi\r")
        await asyncio.wait_for(thinking.wait(), 10)
        await _wait_for_render(ui)
        screen_while_thinking = _screen_text(ui)
        finish.set()
        turn = await asyncio.wait_for(ui.wait_for_input(after_turn=turn), 10)
        screen_when_idle = _screen_text(ui)
        pipe_input.send_text("/exit\r")
        await asyncio.wait_for(running, 10)

    assert "Ctrl-D to quit" in screen_when_idle
    assert "Thinking…" in screen_while_thinking
    assert "ollama:llama3.2" in screen_while_thinking
    assert "Ctrl-C to interrupt" in screen_while_thinking
    assert "Ctrl-D to quit" not in screen_while_thinking


async def test_status_bar_stays_visible_during_tool_approval_and_password_prompts(
    tmp_path,
):
    output = io.StringIO()
    ui = _ui(_config(tmp_path, _LLM), engine_factory=_ReviewingEngine)
    with (
        create_pipe_input() as pipe_input,
        create_app_session(input=pipe_input, output=_TerminalOutput(output)),
    ):
        running = asyncio.ensure_future(ui.run())
        turn = await asyncio.wait_for(ui.wait_for_input(after_turn=0), 10)
        pipe_input.send_text("rm notes.txt\r")
        turn = await asyncio.wait_for(ui.wait_for_input(after_turn=turn), 10)
        screen_during_approval = _screen_text(ui)
        pipe_input.send_text("a\r")
        turn = await asyncio.wait_for(ui.wait_for_input(after_turn=turn), 10)
        pipe_input.send_text("/exit\r")
        await asyncio.wait_for(running, 10)

    assert "[a]pprove" in screen_during_approval
    assert "ollama:llama3.2" in screen_during_approval
    assert "Ctrl-C to interrupt" in screen_during_approval

    fake = FakeConsortiumServer()
    async with running_server(fake=fake) as server:
        pw_output = io.StringIO()
        pw_ui = _ui(_config(tmp_path, _LLM), engine_factory=_Engine)
        with (
            create_pipe_input() as pipe_input,
            create_app_session(input=pipe_input, output=_TerminalOutput(pw_output)),
        ):
            running = asyncio.ensure_future(pw_ui.run())
            turn = await asyncio.wait_for(pw_ui.wait_for_input(after_turn=0), 10)
            pipe_input.send_text(f"/connect admin@127.0.0.1:{server.remote_port}\r")
            turn = await asyncio.wait_for(pw_ui.wait_for_input(after_turn=turn), 10)
            screen_during_password = _screen_text(pw_ui)
            pipe_input.send_text("hunter2\r")
            turn = await asyncio.wait_for(pw_ui.wait_for_input(after_turn=turn), 10)
            pipe_input.send_text("/exit\r")
            await asyncio.wait_for(running, 10)

    assert "Password for admin@" in screen_during_password
    assert "ollama:llama3.2" in screen_during_password
    assert "Ctrl-C to interrupt" in screen_during_password
    assert "hunter2" not in pw_output.getvalue()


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


async def test_ctrl_d_while_editing_json_deletes_character_instead_of_cancelling(
    tmp_path,
):
    engines: list[_ReviewingEngine] = []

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
        pipe_input.send_text("rm notes.txt\r")
        turn = await asyncio.wait_for(ui.wait_for_input(after_turn=turn), 10)
        pipe_input.send_text("e\r")
        turn = await asyncio.wait_for(ui.wait_for_input(after_turn=turn), 10)

        # Move to start (Ctrl-A), delete `{` with Ctrl-D: must NOT cancel the turn.
        await _send_keys(ui, pipe_input, "\x01\x04", expected_keys=2)
        assert ui._terminal_app.is_asking
        assert not ui._terminal_app._ask_buffer.text.startswith("{")

        # Ctrl-K kills from cursor (column 0) to end of line, then enter valid JSON.
        pipe_input.send_text('\x0b{"command": "ls"}\r')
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


async def test_slash_command_completion_menu_is_visible(tmp_path):
    output = io.StringIO()
    ui = _ui(_config(tmp_path, _LLM), engine_factory=_Engine)
    completions_ready = asyncio.Event()

    def on_completions_changed(buf: Any) -> None:
        if buf.complete_state and buf.complete_state.completions:
            completions_ready.set()

    ui._terminal_app._input_buffer.on_completions_changed += on_completions_changed
    with (
        create_pipe_input() as pipe_input,
        create_app_session(input=pipe_input, output=_TerminalOutput(output)),
    ):
        running = asyncio.ensure_future(ui.run())
        await asyncio.wait_for(ui.wait_for_input(after_turn=0), 10)
        pipe_input.send_text("/")
        await asyncio.wait_for(completions_ready.wait(), 10)
        await _wait_for_render(ui)
        screen = _screen_text(ui)
        pipe_input.send_text("\x15/exit\r")
        await asyncio.wait_for(running, 10)

    assert "/help" in screen
    assert "/servers" in screen


async def test_unhandled_event_loop_exception_hides_message_and_deduplicates(tmp_path):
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
    shown = await _type(ui, "/boom", "/exit")

    assert _printed(shown, "Unexpected RuntimeError") == 1
    assert "hunter2" not in shown
    assert "Press ENTER to continue" not in shown


async def test_writer_failure_does_not_hang_flush_output(tmp_path):
    ui = _ui(_config(tmp_path, _LLM), engine_factory=_Engine)
    failed_once = False
    original_write_batch = ui._terminal_app._write_batch

    async def flaky_write_batch(batch):
        nonlocal failed_once
        if not failed_once:
            failed_once = True
            raise OSError("transient console failure")
        await original_write_batch(batch)

    ui._terminal_app._write_batch = flaky_write_batch  # type: ignore[method-assign]
    shown = await _type(ui, "/help", "Still working", "/exit")

    assert "reply to Still working" in shown


async def test_dumb_terminal_runs_line_oriented_fallback(tmp_path, monkeypatch):
    monkeypatch.setenv("TERM", "dumb")
    monkeypatch.setattr("sys.stdin", io.StringIO("/help\n/exit\n"))
    output = io.StringIO()
    ui = _ui(_config(tmp_path, _LLM), engine_factory=_Engine, terminal=_ASCII_TERMINAL)
    with create_app_session(output=_TerminalOutput(output)):
        await asyncio.wait_for(ui.run(), 10)

    shown = output.getvalue()
    assert "Anything else is sent to the model." in shown
    assert shown.isascii()


async def test_dumb_terminal_refuses_tool_approvals_instead_of_accepting_typeahead(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("TERM", "dumb")
    # Buffered `a\n` right after the prompt must never approve a tool call on TERM=dumb.
    monkeypatch.setattr("sys.stdin", io.StringIO("rm notes.txt\na\n/exit\n"))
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
        terminal=_ASCII_TERMINAL,
    )
    with create_app_session(output=_TerminalOutput(output)):
        await asyncio.wait_for(ui.run(), 10)

    shown = output.getvalue()
    assert "Cannot safely confirm tool calls on a dumb terminal" in shown
    assert engines[0].decisions == []
    assert "\x1b[" not in shown


async def test_dumb_terminal_cancellation_during_turn_unwinds_cleanly(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("TERM", "dumb")
    monkeypatch.setattr("sys.stdin", io.StringIO("/slow\n"))
    started = asyncio.Event()

    async def slow(arguments: str) -> bool:
        started.set()
        await asyncio.sleep(10)
        return True

    ui = _ui(_config(tmp_path, _LLM), engine_factory=_Engine, terminal=_ASCII_TERMINAL)
    ui.register_command("/slow", "Wait.", slow)
    with create_app_session(output=_TerminalOutput(io.StringIO())):
        running = asyncio.ensure_future(ui.run())
        await asyncio.wait_for(started.wait(), 10)
        running.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(running, 5)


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


async def test_concurrent_ask_calls_raise_instead_of_overwriting(tmp_path):
    ui = _ui(_config(tmp_path, _LLM), engine_factory=_Engine)
    errors: list[str] = []

    async def double_ask(arguments: str) -> bool:
        first = asyncio.create_task(ui._terminal_app.ask("First? "))
        await asyncio.sleep(0)
        try:
            await ui._terminal_app.ask("Second? ")
        except RuntimeError as exc:
            errors.append(str(exc))
        finally:
            first.cancel()
            await asyncio.gather(first, return_exceptions=True)
        return True

    ui.register_command("/double", "Ask twice.", double_ask)
    await _type(ui, "/double", "/exit")
    assert errors == ["Another prompt is already active."]


async def test_second_ctrl_c_during_flush_still_resets_turn_state(tmp_path):
    ui = _ui(_config(tmp_path, _LLM), engine_factory=_Engine)
    in_flush = asyncio.Event()
    release_flush = asyncio.Event()
    original_flush = ui._terminal_app.flush_output
    intercepted = False

    async def slow_flush(*, raise_on_error: bool = False) -> None:
        nonlocal intercepted
        if not intercepted and ui._terminal_app.is_busy:
            intercepted = True
            in_flush.set()
            try:
                await release_flush.wait()
            except asyncio.CancelledError:
                raise
        await original_flush(raise_on_error=raise_on_error)

    ui._terminal_app.flush_output = slow_flush  # type: ignore[method-assign]

    output = io.StringIO()
    with (
        create_pipe_input() as pipe_input,
        create_app_session(input=pipe_input, output=_TerminalOutput(output)),
    ):
        running = asyncio.ensure_future(ui.run())
        turn = await asyncio.wait_for(ui.wait_for_input(after_turn=0), 10)
        pipe_input.send_text("/help\r")
        await asyncio.wait_for(in_flush.wait(), 10)
        # Ctrl-C during the final flush must still clean up _turn_task and return to idle.
        pipe_input.send_text("\x03")
        turn = await asyncio.wait_for(ui.wait_for_input(after_turn=turn), 10)
        assert not ui._terminal_app.is_busy
        pipe_input.send_text("/exit\r")
        await asyncio.wait_for(running, 10)


async def test_ui_closes_engine_and_still_closes_servers_if_engine_close_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    closed = 0

    class _ClosingEngine(_Engine):
        async def close(self) -> None:
            nonlocal closed
            closed += 1

    ui = _ui(_config(tmp_path, _LLM), engine_factory=_ClosingEngine)
    await _type(ui, "/exit")
    assert closed == 1

    # Even if engine.close() raises, servers.close() still runs on teardown.
    class _FailingCloseEngine(_Engine):
        async def close(self) -> None:
            raise RuntimeError("engine close boom")

    servers_closed = False
    ui2 = _ui(_config(tmp_path, _LLM), engine_factory=_FailingCloseEngine)
    orig_servers_close = Servers.close

    async def _track_servers_close(self: Servers) -> list[str]:
        nonlocal servers_closed
        servers_closed = True
        return await orig_servers_close(self)

    monkeypatch.setattr(Servers, "close", _track_servers_close)
    with pytest.raises(RuntimeError, match="engine close boom"):
        await _type(ui2, "/exit")
    assert servers_closed is True


def _shell_py(folder: Path, name: str, code: str) -> str:
    import os
    import sys

    script = folder / f"{name}.py"
    script.write_text(code, encoding="utf-8")
    prefix = "& " if os.name == "nt" else ""
    return f'{prefix}"{sys.executable}" "{script}"'


async def test_jobs_command_lists_inspects_stops_clears_and_updates_status_bar(
    tmp_path: Path,
) -> None:
    from prompt_toolkit.formatted_text import fragment_list_to_text

    from consortium.harness.tools.shell_tool import ShellJobManager, _find_shell

    _, shell = _find_shell()
    jobs = ShellJobManager()

    class _JobsEngine(_Engine):
        @property
        def shell_jobs(self) -> ShellJobManager:
            return jobs

        async def close(self) -> None:
            await jobs.close()

    ui = _ui(_config(tmp_path, _LLM), engine_factory=_JobsEngine)

    long_cmd = _shell_py(
        tmp_path,
        "long_job",
        "import time; print('alive', flush=True); time.sleep(60)\n",
    )
    fast_cmd = _shell_py(
        tmp_path, "fast_job", "print('done\\x1b[31mred\\x1b[0m', flush=True)\n"
    )
    job1 = await jobs.start(command=long_cmd, root=tmp_path, shell=shell)
    job2 = await jobs.start(command=fast_cmd, root=tmp_path, shell=shell)
    await jobs.get_output(job2["job_id"], wait_seconds=10.0)
    for _ in range(80):
        out = await jobs.get_output(job1["job_id"])
        if "alive" in out["output"]:
            break
        await asyncio.sleep(0.05)

    try:
        shown = await _type(
            ui,
            "/jobs",
            f"/jobs output {job2['job_id']}",
            f"/jobs stop {job1['job_id']}",
            "/jobs clear",
            "/jobs",
            "/exit",
        )
        assert "1 job running" not in fragment_list_to_text(ui._status_bar())
    finally:
        await jobs.close()

    # Status bar showed 1 job running initially, then transitioned to done, then cleared.
    assert "1 job running" in shown
    assert "2 jobs done" in shown
    assert job1["job_id"] in shown
    assert job2["job_id"] in shown
    # ANSI escapes in job output are escaped safely, never emitted raw.
    assert "done\\x1b[31mred\\x1b[0m" in shown
    assert "\x1b[31mred" not in shown
    assert "Cleared 2 finished background jobs." in shown
    assert "No background jobs." in shown


async def test_jobs_command_stop_all_and_manage_interactive(tmp_path: Path) -> None:
    from consortium.harness.tools.shell_tool import ShellJobManager, _find_shell

    _, shell = _find_shell()
    jobs = ShellJobManager()

    class _JobsEngine(_Engine):
        @property
        def shell_jobs(self) -> ShellJobManager:
            return jobs

        async def close(self) -> None:
            await jobs.close()

    ui = _ui(_config(tmp_path, _LLM), engine_factory=_JobsEngine)
    cmd = _shell_py(
        tmp_path, "sleep_job", "import time; print('hi', flush=True); time.sleep(60)\n"
    )
    j1 = await jobs.start(command=cmd, root=tmp_path, shell=shell)
    j2 = await jobs.start(command=cmd, root=tmp_path, shell=shell)

    try:
        shown = await _type(
            ui,
            "/jobs manage",
            f"o {j1['job_id']}",
            "s all",
            "c",
            "q",
            "/exit",
        )
    finally:
        await jobs.close()

    assert "2 jobs running" in shown
    assert f"Stopped 2 background jobs: {j1['job_id']}, {j2['job_id']}." in shown
    assert "Cleared 2 finished background jobs." in shown


async def test_jobs_command_completions_and_unavailable_states(tmp_path: Path) -> None:
    from consortium.harness.tools.shell_tool import ShellJobManager, _find_shell

    # Engine without shell_jobs (no workspace configured).
    ui_no_ws = _ui(_config(tmp_path, _LLM), engine_factory=_Engine)
    shown_no_ws = await _type(ui_no_ws, "/jobs", "/exit")
    assert "no workspace is configured" in shown_no_ws

    # Completions for /jobs subcommands and job ids.
    _, shell = _find_shell()
    jobs = ShellJobManager()

    class _JobsEngine(_Engine):
        @property
        def shell_jobs(self) -> ShellJobManager:
            return jobs

    ui = _ui(_config(tmp_path, _LLM), engine_factory=_JobsEngine)
    ui._engine = _JobsEngine(tmp_path / "harness.yaml")
    cmd = _shell_py(tmp_path, "comp_job", "import time; time.sleep(60)\n")
    j1 = await jobs.start(command=cmd, root=tmp_path, shell=shell)
    try:
        assert set(_completions(ui, "/jobs ")) == {
            "list",
            "output",
            "stop",
            "clear",
            "manage",
        }
        assert set(_completions(ui, "/jobs stop ")) == {"all", j1["job_id"]}
        assert set(_completions(ui, "/jobs output ")) == {j1["job_id"]}
    finally:
        await jobs.close()


async def test_jobs_manage_rejects_extra_args_and_handles_narrow_and_dumb_terminals(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from prompt_toolkit.formatted_text import fragment_list_to_text

    from consortium.harness.tools.shell_tool import ShellJobManager, _find_shell
    from consortium.harness.ui.jobs_view import handle_jobs_command
    from consortium.harness.ui.terminal import ASCII_SYMBOLS

    _, shell = _find_shell()
    jobs = ShellJobManager()
    fast_cmd = _shell_py(
        tmp_path,
        "unicode_job",
        "print('hello\\u2028world\\r日本語テスト' + 'x' * 50, flush=True)\n",
    )
    j1 = await jobs.start(command=fast_cmd, root=tmp_path, shell=shell)
    await jobs.get_output(j1["job_id"], wait_seconds=10.0)

    try:
        # M5 regression: interactive `clear job-1` must error and NOT clear finished jobs.
        emitted: list[str] = []
        errors: list[str] = []
        answers = iter(["clear job-1", "refresh extra", "quit extra", "q"])

        async def _fake_ask(message: str, **kwargs: Any) -> str:
            return next(answers)

        await handle_jobs_command(
            "manage",
            manager=jobs,
            symbols=ASCII_SYMBOLS,
            columns=lambda: 80,
            emit=lambda frags: emitted.append(fragment_list_to_text(frags)),
            error=errors.append,
            ask=_fake_ask,
            notify_state_changed=lambda: None,
        )
        assert len(errors) == 3
        assert any("takes no arguments" in e for e in errors)
        # Job must still exist because `clear job-1` was rejected!
        assert [j["job_id"] for j in jobs.list_jobs()] == [j1["job_id"]]

        # L3 + splitlines regression: render at 20, 40, 80, 120 columns cleanly and
        # keep U+2028 / CR escaped inline instead of splitting fake lines.
        from prompt_toolkit.utils import get_cwidth

        for width in (20, 40, 80, 120):
            list_lines: list[str] = []
            await handle_jobs_command(
                "list",
                manager=jobs,
                symbols=ASCII_SYMBOLS,
                columns=lambda w=width: w,
                emit=lambda frags, target=list_lines: target.append(
                    fragment_list_to_text(frags)
                ),
                error=errors.append,
                ask=_fake_ask,
                notify_state_changed=lambda: None,
            )
            # Every job row line stays within the terminal cell width (excluding the hint line).
            for line in list_lines[:-1]:
                assert get_cwidth(line) <= width

            lines: list[str] = []
            await handle_jobs_command(
                f"output {j1['job_id']}",
                manager=jobs,
                symbols=ASCII_SYMBOLS,
                columns=lambda w=width: w,
                emit=lambda frags, target=lines: target.append(
                    fragment_list_to_text(frags)
                ),
                error=errors.append,
                ask=_fake_ask,
                notify_state_changed=lambda: None,
            )
            combined = "\n".join(lines)
            assert "\\u2028" in combined
            assert "\\r" in combined
            assert "\u2028" not in combined

        # TERM=dumb regression: /jobs and /jobs manage work cleanly on dumb terminals.
        monkeypatch.setenv("TERM", "dumb")

        class _DumbJobsEngine(_Engine):
            @property
            def shell_jobs(self) -> ShellJobManager:
                return jobs

            async def close(self) -> None:
                await jobs.close()

        ui_dumb = _ui(_config(tmp_path, _LLM), engine_factory=_DumbJobsEngine)
        dumb_inputs = iter(["/jobs\n", "/jobs manage\n", "c\n", "q\n", "/exit\n", ""])
        monkeypatch.setattr("sys.stdin.readline", lambda: next(dumb_inputs, ""))
        dumb_out = io.StringIO()
        with create_app_session(output=PlainTextOutput(dumb_out)):
            await asyncio.wait_for(ui_dumb.run(), 10)
        text = dumb_out.getvalue()
        assert j1["job_id"] in text
        assert "Cleared 1 finished background job." in text
    finally:
        await jobs.close()
