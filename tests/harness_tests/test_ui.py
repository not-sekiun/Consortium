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
from consortium.harness.banner import ServerDetails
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
from consortium.harness.session import ServerSession
from consortium.harness.terminal import TerminalSupport
from consortium.harness.ui import HarnessUI
from tests.harness_tests.fakes import FakeConsortiumServer, running_server

pytestmark = pytest.mark.anyio


# Under TERM=dumb (as in some CI runners and IDEs) prompt_toolkit swaps the prompt for
# a bare one without the banner or status bar, which these tests check.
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


async def _type(ui: HarnessUI, *lines: str, output: io.StringIO | None = None) -> str:
    output = io.StringIO() if output is None else output
    with (
        create_pipe_input() as pipe_input,
        create_app_session(input=pipe_input, output=PlainTextOutput(output)),
    ):
        pipe_input.send_text("".join(f"{line}\r" for line in lines))
        await asyncio.wait_for(ui.run(), 10)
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
    **overrides: Any,
) -> HarnessUI:
    return HarnessUI(
        config_path=config_path,
        details_fetcher=details_fetcher,
        terminal=terminal,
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
            pipe_input.send_text("/connect lab\r/connect prod\r")
            running = asyncio.ensure_future(ui.run())
            await asyncio.wait_for(both.wait(), 10)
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
            pipe_input.send_text("/slow\r")
            running = asyncio.ensure_future(ui.run())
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
            pipe_input.send_text("Say hi\r")
            running = asyncio.ensure_future(ui.run())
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
            pipe_input.send_text("Say hi\rSay bye\r/exit\r")
            running = asyncio.ensure_future(ui.run())
            assert await asyncio.to_thread(asked.wait, 10)
            signal.raise_signal(signal.SIGINT)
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
    from consortium.harness.ui import _in_daemon_thread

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
        self, config_path: Path, permissions: Permissions | None = None
    ) -> None:
        super().__init__(config_path, permissions)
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
