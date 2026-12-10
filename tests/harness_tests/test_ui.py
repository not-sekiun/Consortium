import asyncio
import io
import threading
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
from consortium.harness.banner import ServerDetails
from consortium.harness.config import ServerConfig
from consortium.harness.exceptions import (
    BackendUnavailableError,
    ServerRequestError,
)
from consortium.harness.terminal import TerminalSupport
from consortium.harness.ui import HarnessUI

pytestmark = pytest.mark.anyio

# The UI is driven through a pipe, as a user typing, and checked on the text it writes.
# A plain-text output keeps the text but not the cursor movements, so a redrawn prompt
# can appear more than once.

_LLM = "llm:\n  provider: ollama\n  model: llama3.2\n"
_SERVER = (
    "server:\n  remote_host: 127.0.0.1\n  remote_port: 9999\n"
    "  username: admin\n  password: hunter2\n"
)


class _Engine:
    def __init__(self, config_path: Path) -> None:
        self.prompts: list[str] = []

    def run(self, prompt: str) -> str:
        self.prompts.append(prompt)
        return f"reply to {prompt}"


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


async def _no_details(server: ServerConfig | None) -> None:
    return None


_UNICODE_TERMINAL = TerminalSupport(colour_system="truecolor", unicode=True)
_ASCII_TERMINAL = TerminalSupport(colour_system=None, unicode=False)


# A UI whose banner does not reach a server, on a terminal that shows Unicode, unless a
# test says otherwise.
def _ui(
    config_path: Path,
    *,
    details_fetcher: Callable[
        [ServerConfig | None], Awaitable[ServerDetails | None]
    ] = _no_details,
    terminal: TerminalSupport = _UNICODE_TERMINAL,
    **overrides: Any,
) -> HarnessUI:
    return HarnessUI(
        config_path, details_fetcher=details_fetcher, terminal=terminal, **overrides
    )


async def _no_version(server: ServerConfig) -> str:
    raise AssertionError("The server should not be asked.")


async def test_shows_the_banner_then_answers_prompts_with_the_loaded_model(tmp_path):
    engines: list[_Engine] = []

    def engine_factory(config_path: Path) -> _Engine:
        engines.append(_Engine(config_path))
        return engines[-1]

    ui = _ui(_config(tmp_path, _LLM), engine_factory=engine_factory)
    shown = await _type(ui, "Say hi", "/exit")

    assert shown.index("Type /help for commands.") < shown.index("reply to Say hi")
    assert [engine.prompts for engine in engines] == [["Say hi"]]


async def test_a_prompt_typed_while_the_model_loads_waits_for_it(tmp_path):
    waiting = threading.Event()

    # The model finishes loading only once the UI says it is waiting for it.
    def engine_factory(config_path: Path) -> _Engine:
        assert waiting.wait(10)
        return _Engine(config_path)

    ui = _ui(_config(tmp_path, _LLM), engine_factory=engine_factory)
    shown = await _type(
        ui,
        "Say hi",
        "/exit",
        output=_WatchedOutput("Waiting for the model to load", waiting),
    )

    assert "Loading ollama:llama3.2" in shown  # the status bar while loading
    assert shown.index("Waiting for the model to load") < shown.index("reply to Say hi")


async def test_version_prints_the_server_version(tmp_path):
    asked: list[ServerConfig] = []

    async def fetch(server: ServerConfig) -> str:
        asked.append(server)
        return "1.2.3 (Codename)"

    ui = _ui(
        _config(tmp_path, _LLM + _SERVER), engine_factory=_Engine, version_fetcher=fetch
    )
    shown = await _type(ui, "/version", "/exit")

    assert "Server version 1.2.3 (Codename)" in shown
    assert [(server.remote_host, server.remote_port) for server in asked] == [
        ("127.0.0.1", 9999)
    ]


async def test_version_without_a_server_section_says_how_to_add_one(tmp_path):
    ui = _ui(
        _config(tmp_path, _LLM), engine_factory=_Engine, version_fetcher=_no_version
    )
    shown = await _type(ui, "/version", "/exit")

    assert "Add a 'server' section to the harness config." in shown


async def test_a_failed_server_request_is_shown_and_the_ui_continues(tmp_path):
    async def fetch(server: ServerConfig) -> str:
        raise ServerRequestError("Could not get the server version: refused")

    ui = _ui(
        _config(tmp_path, _LLM + _SERVER), engine_factory=_Engine, version_fetcher=fetch
    )
    shown = await _type(ui, "/version", "Still here?", "/exit")

    assert "Could not get the server version: refused" in shown
    assert "reply to Still here?" in shown


async def test_unexpected_errors_name_only_their_type(tmp_path):
    async def fetch(server: ServerConfig) -> str:
        raise RuntimeError("token=hunter2")

    ui = _ui(
        _config(tmp_path, _LLM + _SERVER), engine_factory=_Engine, version_fetcher=fetch
    )
    shown = await _type(ui, "/version", "/exit")

    assert "Unexpected RuntimeError." in shown
    assert "hunter2" not in shown


async def test_a_model_that_fails_to_load_is_reported_and_prompts_are_refused(
    tmp_path,
):
    def engine_factory(config_path: Path) -> _Engine:
        raise BackendUnavailableError("The 'ollama' backend is unavailable.")

    async def fetch(server: ServerConfig) -> str:
        return "1.2.3 (Codename)"

    ui = _ui(
        _config(tmp_path, _LLM + _SERVER),
        engine_factory=engine_factory,
        version_fetcher=fetch,
    )
    shown = await _type(ui, "Say hi", "/version", "/exit")

    assert "No model loaded: The 'ollama' backend is unavailable." in shown
    assert "reply to" not in shown
    # Server commands do not need a model.
    assert "Server version 1.2.3 (Codename)" in shown


def _printed(shown: str, text: str) -> int:
    """How many lines start with `text`: printed output, not the status bar's mark."""
    return sum(line.startswith(text) for line in shown.splitlines())


@pytest.mark.parametrize("load_first", [True, False])
async def test_each_prompt_for_a_model_that_failed_reports_it_once(
    tmp_path, load_first
):
    # The model fails either before the first line, or while that line waits for it.
    release = threading.Event()

    def engine_factory(config_path: Path) -> _Engine:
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
    def engine_factory(config_path: Path) -> _Engine:
        raise BackendUnavailableError("The 'ollama' backend is unavailable.")

    ui = _ui(_config(tmp_path, _LLM), engine_factory=engine_factory)
    shown = await _type(ui, "/help", "/exit")

    assert _printed(shown, "No model loaded: The 'ollama' backend") == 1


async def test_an_unreadable_config_is_reported_in_the_status_bar(tmp_path):
    ui = _ui(
        tmp_path / "missing.yaml",
        engine_factory=_Engine,
        version_fetcher=_no_version,
    )
    shown = await _type(ui, "/version", "/exit")

    assert "✗ No model loaded: Cannot read config file" in shown
    assert "the harness config is not loaded" in shown


async def test_a_terminal_without_unicode_is_shown_only_ascii(tmp_path):
    ui = _ui(
        tmp_path / "missing.yaml",
        engine_factory=_Engine,
        version_fetcher=_no_version,
        terminal=_ASCII_TERMINAL,
    )
    shown = await _type(ui, "/help", "/version", "/exit")

    assert shown.isascii()
    assert "x No model loaded: Cannot read config file" in shown
    assert "\n> " in shown


async def test_help_lists_the_commands_and_unknown_commands_are_refused(tmp_path):
    ui = _ui(_config(tmp_path, _LLM), engine_factory=_Engine)
    shown = await _type(ui, "/help", "/nope", "/exit")

    for command in ("/help", "/version", "/exit"):
        assert command in shown
    assert "Unknown command /nope." in shown


async def test_ctrl_d_quits(tmp_path):
    ui = _ui(_config(tmp_path, _LLM), engine_factory=_Engine)

    shown = await _type(ui, "\x04")

    assert "Type /help for commands." in shown


_RELEASE = ReleaseModel(version="9.9.9", codename="Testing", datetime_released=None)


async def test_the_banner_shows_the_connected_server_details(tmp_path):
    asked: list[ServerConfig | None] = []

    async def details(server: ServerConfig | None) -> ServerDetails:
        asked.append(server)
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
    assert [server.username for server in asked if server] == ["admin"]
    # The banner comes first, then the hint.
    assert shown.index("[Ad astra!]") < shown.index("Type /help for commands.")


async def test_without_a_server_the_banner_shows_it_disconnected(tmp_path):
    ui = _ui(_config(tmp_path, _LLM), engine_factory=_Engine)
    shown = await _type(ui, "/exit")

    assert "Connection Status  : Disconnected" in shown
    assert "Server Information : N/A active listener(s)" in shown
    assert "Harness Release    : v" in shown


async def test_a_failing_details_fetcher_shows_the_server_disconnected(tmp_path):
    async def details(server: ServerConfig | None) -> ServerDetails:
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
        async def details(server: ServerConfig | None) -> ServerDetails:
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

    assert set(_completions(ui, "/")) == {"/help", "/version", "/exit"}
    assert _completions(ui, "/ve") == {
        "/version": "Print the Consortium server's version (through LangGraph)."
    }
    assert _completions(ui, "/nothing") == {}
    # Only the command name completes: not plain prompts or a command's arguments.
    assert _completions(ui, "hello /") == {}
    assert _completions(ui, "/version ") == {}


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
