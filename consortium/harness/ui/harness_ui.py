"""The harness's interactive terminal UI.

Output scrolls in the terminal as usual. A single persistent inline `prompt_toolkit`
application (see `consortium.harness.ui.terminal_app`) owns the bottom chrome: the
horizontal rule, the active prompt or approval pane, the working spinner while a turn
runs, and a status bar that stays visible throughout. Lines starting with ``/`` are
commands, completed as they are typed; anything else goes to the model. A tool call
that needs approval is shown with its risk, and an isolated pane asks what to do with
it. Until the first line is entered, the Consortium banner sits above the prompt over
its twinkling starfield, and fills in the server details as they load; it then stays in
the scrollback as last drawn.
"""

import asyncio
import random
import threading
import time
from collections.abc import Awaitable, Callable, Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from prompt_toolkit.completion import CompleteEvent, Completer, Completion
from prompt_toolkit.document import Document
from prompt_toolkit.formatted_text import StyleAndTextTuples
from prompt_toolkit.styles import Style, merge_styles
from pydantic import SecretStr

from consortium.api.exceptions import ConsortiumAPIError, RestAPIOperationError
from consortium.harness.config import ServerConfig, load_config
from consortium.harness.engine import Engine
from consortium.harness.exceptions import (
    HarnessError,
    ServerNotConnectedError,
    ServerRequestError,
)
from consortium.harness.permissions.policy import Mode, Permissions
from consortium.harness.permissions.review import (
    ReviewDecision,
    Reviewer,
    ReviewItem,
)
from consortium.harness.servers import Servers, parse_address
from consortium.harness.session import (
    ServerDetails,
    ServerSession,
    fetch_server_details,
)
from consortium.harness.tools.shell_tool import ShellJobManager
from consortium.harness.ui import banner
from consortium.harness.ui.jobs_view import (
    handle_jobs_command,
    jobs_completions,
    status_bar_jobs_fragment,
)
from consortium.harness.ui.reply_view import format_reply
from consortium.harness.ui.review_prompt import ask_review
from consortium.harness.ui.terminal import TerminalSupport
from consortium.harness.ui.terminal_app import (
    DEFAULT_APPROVAL_GUARD_SECONDS,
    TerminalApp,
)
from consortium.harness.ui.working import (
    SPINNER_FRAMES_PER_SECOND,
    WorkingIndicator,
    spinner_frame,
)
from consortium.terminal.text import escape_message

_BYPASS_WARNING = (
    "--dangerously-skip-permissions: every tool call runs without asking, forbidden "
    "ones included."
)

# How often the prompt redraws on its own: often enough for the banner's stars to
# twinkle smoothly while it shows, then only as often as the spinner needs.
_BANNER_REFRESH_SECONDS = 1 / banner.FRAMES_PER_SECOND
_REFRESH_SECONDS = 1 / SPINNER_FRAMES_PER_SECOND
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
        "status.jobs": "ansicyan",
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
    arg_completer: Callable[[str], Iterator[Completion]] | None = None


class SlashCommandCompleter(Completer):
    """Completes a slash command's name, and optionally its arguments."""

    def __init__(self, commands: Callable[[], Iterable[SlashCommand]]) -> None:
        self._commands = commands

    def get_completions(
        self, document: Document, complete_event: CompleteEvent
    ) -> Iterator[Completion]:
        text = document.text_before_cursor
        if not text.startswith("/"):
            return
        if not any(c.isspace() for c in text):
            for command in self._commands():
                if command.name.startswith(text):
                    yield Completion(
                        command.name,
                        start_position=-len(text),
                        display_meta=command.description,
                    )
            return
        name, _, rest = text.partition(" ")
        for command in self._commands():
            if command.name == name and command.arg_completer is not None:
                yield from command.arg_completer(rest)
                return


class HarnessUI:
    def __init__(
        self,
        config_path: str | Path,
        # Detected before the UI takes over stdout.
        terminal: TerminalSupport,
        engine_factory: Callable[[Path, Permissions, Servers], Model] = Engine,
        details_fetcher: Callable[
            [ServerSession], Awaitable[ServerDetails | None]
        ] = fetch_server_details,
        permissions: Permissions | None = None,
        overrides: dict[str, Any] | None = None,
        # The server to connect to at startup: the first one if None.
        server: str | None = None,
        *,
        clock: Callable[[], float] = time.monotonic,
        approval_guard_seconds: float = DEFAULT_APPROVAL_GUARD_SECONDS,
    ) -> None:
        self._config_path = Path(config_path)
        self._overrides = overrides
        self._startup_server = server
        self._permissions = Permissions() if permissions is None else permissions
        # Without permissions from the caller, the config file sets the mode.
        self._mode_from_config = permissions is None
        self._engine_factory = engine_factory
        self._details_fetcher = details_fetcher
        self._clock = clock

        self._terminal = terminal
        self._symbols = self._terminal.symbols
        # The banner is shown above the first prompt only.
        self._banner_live = True
        self._sky = banner.Sky(random.Random(), self._terminal)
        self._sky_started = clock()
        self._details: asyncio.Future[ServerDetails | None] | None = None
        self._harness_release = banner.load_release()

        self._config_loaded = False
        self._loading: asyncio.Task[None] | None = None
        self._servers = Servers(configs={})
        self._model_label = "model"
        self._engine: Model | None = None
        self._watched_jobs: ShellJobManager | None = None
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
            "/jobs",
            "List, inspect, or stop background shell jobs.",
            self._jobs_command,
            arg_completer=self._jobs_completions,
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

        self._terminal_app = TerminalApp(
            symbols=self._symbols,
            style=merge_styles([banner.STYLE, _STYLE]),
            colour_depth=self._terminal.colour_depth(),
            completer=self.completer,
            banner_text=self._banner_text,
            is_banner_live=lambda: self._banner_live,
            working_line=self._working_line,
            is_working_active=self._is_working_active,
            status_bar=self._status_bar,
            refresh_interval=self._refresh_interval,
            on_line=self._handle_line,
            on_eof=self._handle_eof,
            on_before_line=self._end_banner,
            clock=clock,
            approval_guard_seconds=approval_guard_seconds,
        )
        self._working = WorkingIndicator(
            self._symbols,
            clock=clock,
            on_change=self._terminal_app.notify_state_changed,
        )

    def register_command(
        self,
        name: str,
        description: str,
        handler: Callable[[str], Awaitable[bool]],
        *,
        arg_completer: Callable[[str], Iterator[Completion]] | None = None,
    ) -> None:
        """Add a slash command: it is dispatched, completed and listed in /help."""
        if not name.startswith("/") or any(c.isspace() for c in name):
            raise ValueError(f"A command name is one word starting with '/': {name!r}")
        self._commands[name] = SlashCommand(
            name, description, handler, arg_completer=arg_completer
        )

    async def wait_for_input(self, after_turn: int = 0) -> int:
        """Wait until the UI has rendered a new input-ready prompt past `after_turn`."""
        return await self._terminal_app.wait_for_input(after_turn=after_turn)

    async def run(self) -> None:
        self._load_config()
        try:
            if self._servers.configs:
                session = self._servers.open(
                    name=self._startup_server or next(iter(self._servers.configs))
                )
                self._details = asyncio.ensure_future(self._details_fetcher(session))
                self._details.add_done_callback(
                    lambda _: self._terminal_app.notify_state_changed()
                )
            if self._config_loaded:
                self._loading = asyncio.create_task(self._load_model())
            await self._terminal_app.run()
        finally:
            tasks = [
                task for task in (self._loading, self._details) if task is not None
            ]
            for task in tasks:
                task.cancel()
            # Settled before the session logs out, so no request is still in flight
            # during teardown.
            await asyncio.gather(*tasks, return_exceptions=True)
            if self._watched_jobs is not None:
                self._watched_jobs.remove_listener(
                    self._terminal_app.notify_state_changed
                )
                self._watched_jobs = None
            try:
                close_engine = getattr(self._engine, "close", None)
                if close_engine is not None:
                    await close_engine()
            finally:
                for problem in await self._servers.close():
                    self._error(problem)

    def _working_line(self, columns: int) -> StyleAndTextTuples:
        return self._working.line(columns=columns)

    def _is_working_active(self) -> bool:
        return self._working.active

    def _is_model_loading(self) -> bool:
        return self._engine is None and self._model_error is None

    def _refresh_interval(self) -> float | None:
        if self._banner_live:
            return _BANNER_REFRESH_SECONDS
        if self._working.active or self._is_model_loading():
            return _REFRESH_SECONDS
        return None

    def _handle_eof(self) -> None:
        self._quitting = True

    # The first prompt has been answered: the banner stays in the scrollback as drawn.
    def _end_banner(self, line: str) -> None:
        if not self._banner_live:
            return
        if line.strip().partition(" ")[0] == "/exit":
            self._quitting = True
            return
        self._banner_live = False
        # While the banner was showing, a model failure was only in the status bar. A
        # line for the model reports it as its answer, so it is not printed twice.
        going_to_model = bool(line.strip() and not line.strip().startswith("/"))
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
        width = self._terminal_app.columns
        fragments: StyleAndTextTuples = []
        if width > banner.ART_WIDTH:
            fragments += self._sky.art_frame(self._clock() - self._sky_started)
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
            config = load_config(
                config_path=self._config_path, overrides=self._overrides
            )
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
        if self._engine is not None:
            jobs = self._shell_jobs()
            if jobs is not None:
                jobs.add_listener(self._terminal_app.notify_state_changed)
                self._watched_jobs = jobs
        # While the banner shows, the status bar has it and it is reported once the
        # banner ends; a prompt waiting for the model reports it as its answer.
        if (
            self._model_error is not None
            and not self._banner_live
            and not self._prompt_waiting_for_model
            and not self._quitting
        ):
            self._report_model_error()
        self._terminal_app.notify_state_changed()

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
                    columns=self._terminal_app.columns,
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
        with self._working.paused():
            return await self._ask_review(item)

    async def _ask_review(self, item: ReviewItem) -> ReviewDecision:
        return await ask_review(
            item,
            symbols=self._symbols,
            columns=lambda: self._terminal_app.columns,
            emit=self._print,
            error=self._error,
            ask=self._ask,
        )

    async def _ask(
        self,
        message: str,
        default: str = "",
        is_password: bool = False,
        guard_typeahead: bool = False,
    ) -> str:
        return await self._terminal_app.ask(
            message,
            default=default,
            is_password=is_password,
            guard_typeahead=guard_typeahead,
        )

    def _shell_jobs(self) -> ShellJobManager | None:
        jobs = getattr(self._engine, "shell_jobs", None)
        return jobs if isinstance(jobs, ShellJobManager) else None

    def _jobs_completions(self, args_text: str) -> Iterator[Completion]:
        return jobs_completions(self._shell_jobs(), args_text)

    async def _jobs_command(self, arguments: str) -> bool:
        if self._engine is None:
            if self._model_error is not None:
                self._report_model_error()
            else:
                self._print(
                    [
                        (
                            "class:hint",
                            "Background jobs are not available until the model "
                            "finishes loading.",
                        )
                    ]
                )
            return True
        manager = self._shell_jobs()
        if manager is None:
            self._print(
                [
                    (
                        "class:hint",
                        "Background shell jobs are unavailable because no workspace "
                        "is configured.",
                    )
                ]
            )
            return True
        await handle_jobs_command(
            arguments,
            manager=manager,
            symbols=self._symbols,
            columns=lambda: self._terminal_app.columns,
            emit=self._print,
            error=self._error,
            ask=self._ask,
            notify_state_changed=self._terminal_app.notify_state_changed,
        )
        return True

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
        self._terminal_app.notify_state_changed()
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
        for (name, config), (style, state) in zip(configs.items(), states, strict=True):
            scheme = "https://" if config.use_tls else ""
            address = (
                f"{scheme}{config.username}@{config.remote_host}:{config.remote_port}"
            )
            self._print(
                [
                    ("class:command", name.ljust(width + 2)),
                    ("", f"{address}  "),
                    (style, escape_message(state)),
                ]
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
            username, host, port, use_tls = parse_address(address=arguments)
            password = await self._ask(
                f"Password for {username}@{host}:{port}: ", is_password=True
            )
            name = await self._servers.add(
                config=ServerConfig(
                    remote_host=host,
                    remote_port=port,
                    username=username,
                    password=SecretStr(password),
                    use_tls=use_tls,
                ),
            )
        elif arguments:
            name = arguments
            await self._servers.connect(name=name)
        else:
            self._error("Which server? Use /connect with a name or user@host:port.")
            return True
        self._print([("class:hint", f"Connected to {name}.")])
        self._terminal_app.notify_state_changed()
        return True

    async def _disconnect_command(self, arguments: str) -> bool:
        if not arguments:
            self._error("Which server? Use /disconnect with a name.")
            return True
        await self._servers.disconnect(name=arguments)
        self._print([("class:hint", f"Disconnected from {arguments}.")])
        self._terminal_app.notify_state_changed()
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
        tail = (
            f"{separator}/help{separator}Ctrl-C to interrupt"
            if self._terminal_app.is_busy or self._terminal_app.is_asking
            else f"{separator}/help{separator}Ctrl-D to quit"
        )
        jobs_fragment = status_bar_jobs_fragment(self._shell_jobs())
        jobs_part: StyleAndTextTuples = (
            [("class:status.hint", separator), jobs_fragment]
            if jobs_fragment is not None
            else []
        )
        return [
            *status,
            *jobs_part,
            ("class:status.hint", separator),
            ("class:status.hint", ", ".join(self._servers.connected) or "no server"),
            ("class:status.hint", separator),
            permissions,
            ("class:status.hint", tail),
        ]

    def _spinner_frame(self) -> str:
        return spinner_frame(self._symbols.spinner, self._clock())

    def _error(self, message: str) -> None:
        self._print([("class:error", escape_message(message))])

    def _print(self, fragments: StyleAndTextTuples) -> None:
        self._terminal_app.emit(fragments)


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

    threading.Thread(target=work, daemon=True).start()
    return await future


def _first_line(text: str) -> str:
    return text.splitlines()[0] if text else ""
