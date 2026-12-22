"""The harness's interactive terminal UI.

Output scrolls in the terminal as usual. The prompt sits at the bottom, below a rule,
with a status bar under it that shows the model loading, the loaded model, or why no
model is loaded, the connected servers, and the permission mode. Lines starting with ``/`` are commands,
completed as they are typed; anything else goes to the model. A tool call that needs
approval is shown with its risk, and the prompt asks what to do with it. While the model
works, a spinner below the output says so, with how long it has taken. Until the first
line is entered, the Consortium
banner sits above the prompt over its twinkling starfield, and fills in the server
details as they load; it then stays in the scrollback as last drawn.
"""

import asyncio
import contextlib
import json
import random
import signal
import threading
import time
from collections.abc import Awaitable, Callable, Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path
from types import FrameType
from typing import Any, Protocol

from loguru import logger
from prompt_toolkit import PromptSession, print_formatted_text
from prompt_toolkit.application import (
    get_app_or_none,
    get_app_session,
    run_in_terminal,
)
from prompt_toolkit.completion import CompleteEvent, Completer, Completion
from prompt_toolkit.document import Document
from prompt_toolkit.filters import Condition
from prompt_toolkit.formatted_text import FormattedText, StyleAndTextTuples
from prompt_toolkit.layout import (
    ConditionalContainer,
    FormattedTextControl,
    HSplit,
    Layout,
    Window,
)
from prompt_toolkit.patch_stdout import patch_stdout
from prompt_toolkit.styles import Style, merge_styles
from pydantic import SecretStr

from consortium.api.exceptions import ConsortiumAPIError, RestAPIOperationError
from consortium.harness import banner
from consortium.harness.arguments_view import escape_unprintable, format_arguments
from consortium.harness.banner import ServerDetails, fetch_server_details
from consortium.harness.config import ServerConfig, load_config
from consortium.harness.engine import Engine
from consortium.harness.exceptions import (
    HarnessError,
    ServerNotConnectedError,
    ServerRequestError,
)
from consortium.harness.permissions.policy import Decision, Mode, Permissions
from consortium.harness.permissions.review import (
    Approve,
    Edit,
    Reject,
    ReviewDecision,
    Reviewer,
    ReviewItem,
)
from consortium.harness.reply_view import format_reply
from consortium.harness.servers import Servers, parse_address
from consortium.harness.session import ServerSession
from consortium.harness.terminal import TerminalSupport, detect_terminal
from consortium.harness.working import WorkingIndicator, spinner_frame

_REVIEW_QUESTION = "[a]pprove, approve for the [s]ession, [e]dit or [r]eject? "
_BYPASS_WARNING = (
    "--dangerously-skip-permissions: every tool call runs without asking, forbidden "
    "ones included."
)

# How often the prompt redraws on its own: often enough for the banner's stars to
# twinkle smoothly while it shows, then only as often as the status bar needs.
_BANNER_REFRESH_SECONDS = 1 / banner.FRAMES_PER_SECOND
_REFRESH_SECONDS = 0.1
# How long /servers waits for each server to answer.
_SERVER_CHECK_TIMEOUT_SECONDS = 10

_STYLE = Style.from_dict(
    {
        "rule": "ansibrightblack",
        "prompt": "bold",
        "bottom-toolbar": "noreverse bg:default",
        "status.loading": "ansiyellow",
        "status.ready": "ansigreen",
        "status.error": "ansired",
        "status.hint": "ansibrightblack",
        "hint": "ansibrightblack",
        "marker": "ansigreen",
        "error": "ansired",
        "command": "bold",
        "warning": "ansiyellow",
        "argument": "ansicyan",
        "risk.safe": "ansigreen",
        "risk.risky": "ansiyellow",
        "risk.forbidden": "bold ansired",
        "working": "ansiyellow",
        "working.hint": "ansibrightblack",
    }
)


class Model(Protocol):
    """What the UI needs from a loaded model: `Engine` provides it."""

    # Whether the last answer's turn replaced older messages with a summary.
    summarized: bool

    async def arun(self, prompt: str, reviewer: Reviewer) -> str: ...

    def reset(self) -> None: ...


@dataclass(frozen=True)
class SlashCommand:
    name: str
    description: str
    # Runs with the text after the name; returns False when the harness should quit.
    handler: Callable[[str], Awaitable[bool]]


class SlashCommandCompleter(Completer):
    """Completes a slash command's name, with its description beside each choice."""

    def __init__(self, commands: Callable[[], Iterable[SlashCommand]]) -> None:
        self._commands = commands

    def get_completions(
        self, document: Document, complete_event: CompleteEvent
    ) -> Iterator[Completion]:
        text = document.text_before_cursor
        if not text.startswith("/") or any(c.isspace() for c in text):
            return
        for command in self._commands():
            if command.name.startswith(text):
                yield Completion(
                    command.name,
                    start_position=-len(text),
                    display_meta=command.description,
                )


class HarnessUI:
    def __init__(
        self,
        config_path: str | Path,
        engine_factory: Callable[[Path, Permissions, Servers], Model] = Engine,
        details_fetcher: Callable[
            [ServerSession], Awaitable[ServerDetails | None]
        ] = fetch_server_details,
        terminal: TerminalSupport | None = None,
        permissions: Permissions | None = None,
    ) -> None:
        self._config_path = Path(config_path)
        self._permissions = Permissions() if permissions is None else permissions
        # Without permissions from the caller, the config file sets the mode.
        self._mode_from_config = permissions is None
        self._engine_factory = engine_factory
        self._details_fetcher = details_fetcher

        # Detected now, before the UI takes over stdout.
        self._terminal = detect_terminal() if terminal is None else terminal
        self._symbols = self._terminal.symbols
        self._working = WorkingIndicator(
            self._symbols, _STYLE, self._terminal.colour_depth()
        )
        # The banner is shown above the first prompt only.
        self._banner_live = True
        self._sky = banner.Sky(random.Random(), self._terminal)
        self._sky_started = time.monotonic()
        self._details: asyncio.Future[ServerDetails | None] | None = None
        self._harness_release = banner.load_release()

        self._config_loaded = False
        self._loading: asyncio.Task[None] | None = None
        self._servers = Servers(configs={})
        self._model_label = "model"
        self._engine: Model | None = None
        self._model_error: str | None = None
        # The full error is printed once; later reports give its first line.
        self._model_error_printed = False
        # Set while a prompt waits for the model to load; it reports a failure itself.
        self._prompt_waiting_for_model = False
        # Set once the operator quits: nothing more is reported then.
        self._quitting = False

        self._commands: dict[str, SlashCommand] = {}
        self.completer = SlashCommandCompleter(lambda: self._commands.values())
        self.register_command("/help", "Show the commands.", self._help_command)
        self.register_command(
            "/servers",
            "Show the Consortium servers, and which are connected.",
            self._servers_command,
        )
        self.register_command(
            "/connect",
            "Connect to a server: its name, or user@host:port.",
            self._connect_command,
        )
        self.register_command(
            "/disconnect",
            "Disconnect from a server, by its name.",
            self._disconnect_command,
        )
        self.register_command(
            "/clear",
            "Forget the conversation and start a new one.",
            self._clear_command,
        )
        self.register_command(
            "/permissions",
            "Show the permission mode, or set it: "
            + ", ".join(mode.value for mode in Mode)
            + ".",
            self._permissions_command,
        )
        self.register_command(
            "/exit", "Quit the harness. Ctrl-D also quits.", self._exit_command
        )

    def register_command(
        self, name: str, description: str, handler: Callable[[str], Awaitable[bool]]
    ) -> None:
        """Add a slash command: it is dispatched, completed and listed in /help."""
        if not name.startswith("/") or any(c.isspace() for c in name):
            raise ValueError(f"A command name is one word starting with '/': {name!r}")
        self._commands[name] = SlashCommand(name, description, handler)

    async def run(self) -> None:
        # The REST transport logs every request; that would write over the UI.
        logger.disable("consortium.api")
        try:
            self._load_config()
            try:
                if self._servers.configs:
                    session = self._servers.open(name=next(iter(self._servers.configs)))
                    self._details = asyncio.ensure_future(
                        self._details_fetcher(session)
                    )
                if self._config_loaded:
                    self._loading = asyncio.create_task(self._load_model())
                await self._read_lines()
            finally:
                tasks = [
                    task for task in (self._loading, self._details) if task is not None
                ]
                for task in tasks:
                    task.cancel()
                # Settled before the session logs out and REST logging comes
                # back, so no request is still in flight during teardown.
                await asyncio.gather(*tasks, return_exceptions=True)
                for problem in await self._servers.close():
                    self._error(problem)
        finally:
            logger.enable("consortium.api")

    async def _read_lines(self) -> None:
        session: PromptSession[str] = PromptSession(
            message=self._prompt_message,
            bottom_toolbar=self._status_bar,
            completer=self.completer,
            complete_while_typing=True,
            style=merge_styles([banner.STYLE, _STYLE]),
            color_depth=self._terminal.colour_depth(),
        )
        # prompt_toolkit postpones each redraw by up to 10 ms while other callbacks are
        # ready, re-queuing it through the loop's thread-safe wakeup. On Windows that
        # wakeup is itself a ready callback, so every redraw spun the CPU for the whole
        # 10 ms. Nothing here competes with redraws for the loop, so draw at once.
        session.app.max_render_postpone_time = None
        # The banner gets a window of its own above the prompt. As part of a multi-line
        # prompt message, prompt_toolkit would split it into one fragment per character
        # several times a redraw, which cost more than drawing the stars. The final
        # render as the first line is accepted stays in the scrollback, banner and all.
        banner_window = ConditionalContainer(
            Window(
                FormattedTextControl(self._banner_text),
                dont_extend_height=True,
                wrap_lines=True,
            ),
            filter=Condition(lambda: self._banner_live),
        )
        session.layout = Layout(
            HSplit([banner_window, session.layout.container]),
            focused_element=session.layout.current_window,
        )
        session.app.layout = session.layout
        with patch_stdout(raw=True):
            while True:
                line: str | None = None
                try:
                    line = await session.prompt_async(
                        refresh_interval=(
                            _BANNER_REFRESH_SECONDS
                            if self._banner_live
                            else _REFRESH_SECONDS
                        )
                    )
                except KeyboardInterrupt:
                    continue
                except EOFError:
                    self._quitting = True
                    return
                finally:
                    self._end_banner(line)
                if not await self._handle_line_until_ctrl_c(line.strip()):
                    return

    # The first prompt has been answered (with `line`, or None when it was abandoned):
    # the banner stays in the scrollback as drawn.
    def _end_banner(self, line: str | None) -> None:
        if not self._banner_live:
            return
        self._banner_live = False
        if line is not None and line.strip().partition(" ")[0] == "/exit":
            self._quitting = True
        # While the banner was showing, a model failure was only in the status bar. A
        # line for the model reports it as its answer, so it is not printed twice.
        going_to_model = bool(
            line and line.strip() and not line.strip().startswith("/")
        )
        if self._model_error is not None and not going_to_model and not self._quitting:
            self._report_model_error()

    # Says why no model is loaded: in full the first time, then by its first line.
    def _report_model_error(self) -> None:
        message = self._model_error or ""
        if self._model_error_printed:
            message = _first_line(message)
        self._model_error_printed = True
        self._error(f"No model loaded: {message}")

    def _server_details(self) -> ServerDetails | None:
        if self._details is None or not self._details.done():
            return None
        if self._details.cancelled() or self._details.exception() is not None:
            return None
        return self._details.result()

    def _banner_text(self) -> StyleAndTextTuples:
        app = get_app_or_none()
        width = app.output.get_size().columns if app is not None else 80
        fragments: StyleAndTextTuples = []
        if width > banner.ART_WIDTH:
            fragments += self._sky.art_frame(time.monotonic() - self._sky_started)
            fragments.append(("", "\n"))
        fragments += banner.details_lines(
            self._server_details(),
            self._harness_release,
            loading=self._details is not None and not self._details.done(),
            symbols=self._symbols,
        )
        if self._permissions.bypass:
            fragments += [("", "\n"), ("class:error", _BYPASS_WARNING)]
        fragments += [
            ("", "\n"),
            # The prompt's own window starts on the next line.
            ("class:hint", "Type /help for commands."),
        ]
        return fragments

    # The prompt reads Ctrl-C as a key, and clears the line. Once a line is entered
    # nothing reads keys, so Ctrl-C arrives as SIGINT, which `asyncio.run()` answers by
    # cancelling the whole UI. Instead it cancels only the line's handling (a model
    # answering, say), and the prompt comes back. Returns False when the harness should
    # quit.
    async def _handle_line_until_ctrl_c(self, line: str) -> bool:
        handling = asyncio.ensure_future(self._handle_line(line))
        try:
            with _ctrl_c_cancels(handling):
                await asyncio.wait([handling])
        except asyncio.CancelledError as exc:
            handling.cancel()
            results = await asyncio.gather(handling, return_exceptions=True)
            if results and isinstance(results[0], Exception):
                exc.add_note(f"Active command cleanup also failed: {results[0]}")
            raise
        if handling.cancelled():
            self._print([("class:hint", "Interrupted.")])
            return True
        return handling.result()

    # Returns False when the harness should quit.
    async def _handle_line(self, line: str) -> bool:
        try:
            if not line:
                return True
            if not line.startswith("/"):
                await self._ask_model(prompt=line)
                return True
            name, _, arguments = line.partition(" ")
            command = self._commands.get(name)
            if command is None:
                self._error(f"Unknown command {name}. Type /help for commands.")
                return True
            return await command.handler(arguments.strip())
        except HarnessError as exc:
            self._error(str(exc))
        except Exception as exc:  # noqa: BLE001 - keep the UI alive; messages may hold secrets
            self._error(f"Unexpected {type(exc).__name__}.")
        return True

    # Reading the file is quick, so the status bar names the model from the start.
    def _load_config(self) -> None:
        try:
            config = load_config(self._config_path)
        except HarnessError as exc:
            self._model_error = str(exc)
            return
        self._config_loaded = True
        if self._mode_from_config:
            self._permissions.mode = config.permissions.mode
        self._servers = Servers(configs=config.servers)
        self._model_label = f"{config.llm.provider}:{config.llm.model}"

    async def _load_model(self) -> None:
        try:
            self._engine = await _in_daemon_thread(
                self._engine_factory,
                self._config_path,
                self._permissions,
                self._servers,
            )
        except HarnessError as exc:
            self._model_error = str(exc)
        except Exception as exc:  # noqa: BLE001 - provider errors may hold credentials
            self._model_error = f"Unexpected {type(exc).__name__} while loading."
        # While the banner shows, the status bar has it and it is reported once the
        # banner ends; a prompt waiting for the model reports it as its answer.
        if (
            self._model_error is not None
            and not self._banner_live
            and not self._prompt_waiting_for_model
            and not self._quitting
        ):
            self._report_model_error()
        app = get_app_or_none()
        if app is not None:
            app.invalidate()

    async def _ask_model(self, prompt: str) -> None:
        if self._loading is not None and not self._loading.done():
            self._prompt_waiting_for_model = True
            try:
                with self._working.shown("Waiting for the model to load"):
                    await asyncio.shield(self._loading)
            finally:
                self._prompt_waiting_for_model = False
        if self._engine is None:
            self._report_model_error()
            return
        with self._working.shown("Thinking"):
            reply = await self._engine.arun(prompt, self._review)
        if self._engine.summarized:
            self._print(
                [
                    (
                        "class:hint",
                        "The conversation grew long, so its older part was replaced "
                        "with a summary.",
                    )
                ]
            )
        self._print(
            [
                ("class:marker", f"{self._symbols.bullet} "),
                *format_reply(
                    reply=reply,
                    terminal=self._terminal,
                    columns=get_app_session().output.get_size().columns,
                    indent="  ",
                ),
            ]
        )

    async def _exit_command(self, arguments: str) -> bool:
        self._quitting = True
        return False

    # Asks what to do with a tool call the model wants to make. Ctrl-C or Ctrl-D here
    # interrupts the whole turn, as Ctrl-C does while the model answers.
    async def _review(self, item: ReviewItem) -> ReviewDecision:
        # The question has a prompt of its own, which the indicator would draw over.
        with self._working.paused():
            return await self._ask_review(item)

    async def _ask_review(self, item: ReviewItem) -> ReviewDecision:
        risk = item.classification.risk
        self._print(
            [
                ("class:warning", f"{self._symbols.bullet} "),
                ("class:command", item.tool),
                ("", " needs approval: "),
                (f"class:risk.{risk.value}", risk.value),
            ]
        )
        self._print(
            [("class:hint", f"  {escape_unprintable(item.classification.reason)}")]
        )
        self._print(
            [
                ("", "\n"),
                *format_arguments(
                    args=item.args,
                    columns=get_app_session().output.get_size().columns,
                    gutter=self._symbols.gutter,
                ),
                ("", "\n"),
            ]
        )
        while True:
            answer = (await self._ask(_REVIEW_QUESTION)).strip().lower()
            if answer in ("a", "approve", "y", "yes"):
                return Approve()
            if answer in ("s", "session"):
                return Approve(for_session=True)
            if answer in ("e", "edit"):
                edit = await self._edit(item)
                if edit is not None:
                    return edit
            elif answer in ("r", "reject", "n", "no"):
                reason = await self._ask("Reason for the model (optional): ")
                return Reject(reason.strip())
            else:
                self._error("Answer a, s, e or r.")

    async def _edit(self, item: ReviewItem) -> Edit | None:
        text = await self._ask(
            "Arguments (JSON): ", default=json.dumps(dict(item.args), default=str)
        )
        try:
            args = json.loads(text)
        except json.JSONDecodeError:
            self._error("That is not valid JSON.")
            return None
        if not isinstance(args, dict):
            self._error("The arguments must be a JSON object.")
            return None
        verdict = item.recheck(args)
        reason = escape_unprintable(verdict.classification.reason)
        if verdict.decision is Decision.DENY:
            self._error(f"Still refused: {reason}")
            return None
        risk = verdict.classification.risk
        self._print(
            [
                ("class:hint", "  Edited call: "),
                (f"class:risk.{risk.value}", risk.value),
                ("class:hint", f". {reason}"),
            ]
        )
        return Edit(args)

    async def _ask(
        self, message: str, default: str = "", is_password: bool = False
    ) -> str:
        session: PromptSession[str] = PromptSession()
        try:
            return await session.prompt_async(
                message, default=default, is_password=is_password
            )
        except KeyboardInterrupt, EOFError:
            raise asyncio.CancelledError from None

    async def _permissions_command(self, arguments: str) -> bool:
        if arguments:
            try:
                self._permissions.mode = Mode(arguments.lower().replace("-", "_"))
            except ValueError:
                modes = ", ".join(mode.value for mode in Mode)
                self._error(
                    f"Unknown permission mode {arguments}. Use one of: {modes}."
                )
                return True
        mode = self._permissions.mode
        self._print(
            [
                ("class:marker", f"{self._symbols.bullet} "),
                ("", f"Permission mode {mode.value}: {mode.description}."),
            ]
        )
        if self._permissions.bypass:
            self._print([("class:error", _BYPASS_WARNING)])
        return True

    async def _clear_command(self, arguments: str) -> bool:
        if self._engine is not None:
            self._engine.reset()
        self._print([("class:hint", "Conversation cleared.")])
        return True

    async def _servers_command(self, arguments: str) -> bool:
        configs = self._servers.configs
        if not configs:
            self._print(
                [
                    (
                        "class:hint",
                        "No servers. Add them under 'servers' in the harness config, "
                        "or use /connect user@host:port.",
                    )
                ]
            )
            return True
        states = await asyncio.gather(*(self._server_state(name) for name in configs))
        width = max(len(name) for name in configs)
        for (name, config), state in zip(configs.items(), states, strict=True):
            address = f"{config.username}@{config.remote_host}:{config.remote_port}"
            self._print(
                [("class:command", name.ljust(width + 2)), ("", f"{address}  "), state]
            )
        return True

    # Asks a connected server for its version, which also shows that it still answers.
    async def _server_state(self, name: str) -> tuple[str, str]:
        try:
            async with asyncio.timeout(_SERVER_CHECK_TIMEOUT_SECONDS):
                async with self._servers.session(name=name).rest_api() as rest_api:
                    release = await rest_api.get_server_release()
        except ServerNotConnectedError:
            return ("class:hint", "not connected")
        except TimeoutError:
            return ("class:error", "not answering")
        except RestAPIOperationError as exc:
            return ("class:error", f"answered with an error: {exc}")
        except ServerRequestError as exc:
            return ("class:error", str(exc))
        except ConsortiumAPIError as exc:
            return ("class:error", f"not answering: {exc}")
        return (
            "class:marker",
            f"connected, v{release.version} ({release.codename})",
        )

    async def _connect_command(self, arguments: str) -> bool:
        if "@" in arguments:
            username, host, port = parse_address(address=arguments)
            password = await self._ask(
                f"Password for {username}@{host}:{port}: ", is_password=True
            )
            name = await self._servers.add(
                config=ServerConfig(
                    remote_host=host,
                    remote_port=port,
                    username=username,
                    password=SecretStr(password),
                ),
            )
        elif arguments:
            name = arguments
            await self._servers.connect(name=name)
        else:
            self._error("Which server? Use /connect with a name or user@host:port.")
            return True
        self._print([("class:hint", f"Connected to {name}.")])
        return True

    async def _disconnect_command(self, arguments: str) -> bool:
        if not arguments:
            self._error("Which server? Use /disconnect with a name.")
            return True
        await self._servers.disconnect(name=arguments)
        self._print([("class:hint", f"Disconnected from {arguments}.")])
        return True

    async def _help_command(self, arguments: str) -> bool:
        width = max(len(name) for name in self._commands)
        for command in self._commands.values():
            self._print(
                [
                    ("class:command", command.name.ljust(width + 2)),
                    ("", command.description),
                ]
            )
        self._print([("class:hint", "Anything else is sent to the model.")])
        return True

    def _prompt_message(self) -> StyleAndTextTuples:
        app = get_app_or_none()
        width = app.output.get_size().columns if app is not None else 80
        # One column short: a full-width line wraps in some terminals.
        return [
            ("class:rule", self._symbols.rule * (width - 1) + "\n"),
            ("class:prompt", f"{self._symbols.prompt} "),
        ]

    def _status_bar(self) -> StyleAndTextTuples:
        if self._engine is not None:
            status = [
                ("class:status.ready", f"{self._symbols.bullet} {self._model_label}")
            ]
        elif self._model_error is not None:
            status = [
                (
                    "class:status.error",
                    f"{self._symbols.cross} No model loaded: "
                    f"{_first_line(self._model_error)}",
                )
            ]
        else:
            status = [
                (
                    "class:status.loading",
                    f"{self._spinner_frame()} Loading "
                    f"{self._model_label}{self._symbols.ellipsis}",
                )
            ]
        separator = f"  {self._symbols.separator}  "
        if self._permissions.bypass:
            permissions = ("class:status.error", "permissions skipped")
        else:
            permissions = ("class:status.hint", self._permissions.mode.value)
        return [
            *status,
            ("class:status.hint", separator),
            ("class:status.hint", ", ".join(self._servers.connected) or "no server"),
            ("class:status.hint", separator),
            permissions,
            ("class:status.hint", f"{separator}/help{separator}Ctrl-D to quit"),
        ]

    def _spinner_frame(self) -> str:
        return spinner_frame(self._symbols.spinner, time.monotonic())

    def _error(self, message: str) -> None:
        self._print([("class:error", message)])

    # Prints above the prompt when it is showing, and plainly otherwise, in place of the
    # working indicator, which comes back below it.
    def _print(self, fragments: StyleAndTextTuples) -> None:
        self._working.clear()

        def write() -> None:
            print_formatted_text(FormattedText(fragments), style=_STYLE)

        app = get_app_or_none()
        if app is not None and app.is_running:
            run_in_terminal(write, in_executor=False)
        else:
            write()


@contextlib.contextmanager
def _ctrl_c_cancels(task: asyncio.Future[Any]) -> Iterator[None]:
    """While in the block, Ctrl-C (SIGINT) cancels `task` instead of the main task."""
    # Only the main thread can set a signal handler, and a handler installed outside
    # Python cannot be put back. In either case Ctrl-C keeps its usual effect.
    previous = signal.getsignal(signal.SIGINT)
    if threading.current_thread() is not threading.main_thread() or previous is None:
        yield
        return
    loop = asyncio.get_running_loop()

    def cancel_task(signal_number: int, frame: FrameType | None) -> None:
        loop.call_soon_threadsafe(task.cancel)

    signal.signal(signal.SIGINT, cancel_task)
    try:
        yield
    finally:
        signal.signal(signal.SIGINT, previous)


async def _in_daemon_thread[T](function: Callable[..., T], *arguments: object) -> T:
    """Run a blocking call in a daemon thread, and wait for it without blocking.

    Loading a model is a blocking call that cannot be interrupted (asking it is
    asynchronous, and is cancelled). In `asyncio.to_thread()` it would hold up Ctrl-C
    and /exit: on its way out `asyncio.run()` waits for the default executor's
    threads, and so does the interpreter. A daemon thread is left behind instead, and
    its result discarded.
    """
    loop = asyncio.get_running_loop()
    future: asyncio.Future[T] = loop.create_future()

    def settle(result: T | None, error: BaseException | None) -> None:
        if future.done():
            return
        if isinstance(error, StopIteration):
            # A future refuses StopIteration, and the waiter would never wake.
            wrapped = RuntimeError("The call raised StopIteration.")
            wrapped.__cause__ = error
            error = wrapped
        if error is not None:
            future.set_exception(error)
        else:
            future.set_result(result)  # type: ignore[arg-type]

    def work() -> None:
        try:
            result = function(*arguments)
        except BaseException as error:  # noqa: BLE001 - handed to the waiting task
            outcome: tuple[T | None, BaseException | None] = (None, error)
        else:
            outcome = (result, None)
        try:
            loop.call_soon_threadsafe(settle, *outcome)
        except RuntimeError:
            # The loop has closed: the harness has quit and nobody is waiting.
            pass

    threading.Thread(target=work, name="harness-call", daemon=True).start()
    return await future


def _first_line(text: str) -> str:
    return text.splitlines()[0] if text else text
