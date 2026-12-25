"""Persistent inline terminal shell built on a single `prompt_toolkit` `Application`.

Instead of tearing down `PromptSession` between turns and writing raw ANSI escapes to
stdout while the model thinks, one `Application(full_screen=False)` stays mounted for
the entire session:

- Permanent output (replies, tool details, submitted prompts, final banner frame) is
  emitted above the live chrome into native terminal scrollback through a serialized
  `run_in_terminal()` queue using synchronous `prompt_toolkit.renderer.print_formatted_text`.
- The bottom chrome always keeps the status bar visible, swapping cleanly between the
  main input prompt (usable as a draft during model turns with Enter disabled, and
  read-only during slash commands so password type-ahead never lands in the draft),
  the working indicator above the rule, and an isolated prompt pane for tool approvals,
  JSON edits, and passwords.
- Keystrokes buffered before an ask pane opens are drained (while preserving POSIX CPR
  replies), and guarded prompts enforce a sliding quiet period starting after the first
  frame that actually displays the prompt.
"""

import asyncio
import collections
import contextlib
import dataclasses
import enum
import pathlib
import signal
import sys
import threading
import time
import traceback
from collections.abc import Awaitable, Callable, Generator
from types import FrameType
from typing import Any

from prompt_toolkit.application import Application, get_app_session, run_in_terminal
from prompt_toolkit.buffer import Buffer
from prompt_toolkit.clipboard import (
    Clipboard,
    DummyClipboard,
    DynamicClipboard,
    InMemoryClipboard,
)
from prompt_toolkit.completion import Completer
from prompt_toolkit.document import Document
from prompt_toolkit.filters import Condition, has_focus, is_done
from prompt_toolkit.formatted_text import FormattedText, StyleAndTextTuples
from prompt_toolkit.history import DummyHistory, InMemoryHistory
from prompt_toolkit.input.typeahead import get_typeahead
from prompt_toolkit.key_binding import KeyBindings, KeyPress, KeyPressEvent
from prompt_toolkit.keys import Keys
from prompt_toolkit.layout import (
    ConditionalContainer,
    Dimension,
    Float,
    FloatContainer,
    FormattedTextControl,
    HSplit,
    Layout,
    Window,
)
from prompt_toolkit.layout.controls import BufferControl
from prompt_toolkit.layout.menus import CompletionsMenu
from prompt_toolkit.layout.processors import (
    BeforeInput,
    ConditionalProcessor,
    PasswordProcessor,
    Processor,
)
from prompt_toolkit.output import ColorDepth, Output
from prompt_toolkit.output.plain_text import PlainTextOutput
from prompt_toolkit.patch_stdout import patch_stdout
from prompt_toolkit.renderer import print_formatted_text as render_formatted_text
from prompt_toolkit.styles import BaseStyle
from prompt_toolkit.utils import is_dumb_terminal

from consortium.api.models.terminal_text import escape_text
from consortium.harness.ui.terminal import Symbols

DEFAULT_APPROVAL_GUARD_SECONDS = 0.2
_MAX_INPUT_DRAIN_READS = 32
_COMPLETION_MENU_MAX_ROWS = 8


class _Pane(enum.Enum):
    MAIN = "main"
    ASK = "ask"


@dataclasses.dataclass
class _AskRequest:
    """State for one active ask/approval/password prompt."""

    message: str
    is_password: bool
    guard_seconds: float
    future: asyncio.Future[str]
    clipboard: Clipboard
    rendered: bool = False
    # While guarded, starts at +inf until the first rendered frame sets a real
    # deadline; each ignored key extends it so continuous typing requires a pause.
    ignore_until: float = 0.0


class TerminalApp:
    """Single inline `prompt_toolkit` application owning screen, keys, and scrollback."""

    def __init__(
        self,
        *,
        symbols: Symbols,
        style: BaseStyle,
        colour_depth: ColorDepth | None,
        completer: Completer,
        banner_text: Callable[[], StyleAndTextTuples],
        is_banner_live: Callable[[], bool],
        working_line: Callable[[int], StyleAndTextTuples],
        is_working_active: Callable[[], bool],
        status_bar: Callable[[], StyleAndTextTuples],
        refresh_interval: Callable[[], float | None],
        on_line: Callable[[str], Awaitable[bool]],
        on_eof: Callable[[], None],
        on_before_line: Callable[[str], None] | None = None,
        clock: Callable[[], float] = time.monotonic,
        approval_guard_seconds: float = DEFAULT_APPROVAL_GUARD_SECONDS,
    ) -> None:
        self._symbols = symbols
        self._style = style
        self._colour_depth = colour_depth
        self._banner_text = banner_text
        self._is_banner_live = is_banner_live
        self._working_line = working_line
        self._is_working_active = is_working_active
        self._status_bar = status_bar
        self._refresh_interval = refresh_interval
        self._on_line = on_line
        self._on_eof = on_eof
        self._on_before_line = on_before_line
        self._clock = clock
        self._approval_guard_seconds = approval_guard_seconds

        self._pane = _Pane.MAIN
        self._app: Application[None] | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._main_clipboard = InMemoryClipboard()
        self._ask: _AskRequest | None = None
        self._ask_in_progress = False
        self._last_write_error: Exception | None = None

        # Main input buffer (with history and slash-command completion).
        # Drafting is allowed during model turns, but disabled during slash commands so
        # type-ahead before a password prompt cannot echo unmasked into the draft.
        self._allow_draft = True
        self._input_buffer = Buffer(
            name="main_input",
            completer=completer,
            complete_while_typing=True,
            multiline=False,
            history=InMemoryHistory(),
            read_only=Condition(self._is_main_read_only),
        )
        # Isolated buffer for approvals, edits, and passwords: never shares history,
        # completions, clipboard, or draft text with the main prompt.
        self._ask_buffer = Buffer(
            name="ask_input",
            multiline=False,
            history=DummyHistory(),
            read_only=Condition(self._is_ask_guarded),
        )

        self._turn_task: asyncio.Task[Any] | None = None
        self._turn_started = False
        self._key_arrived_while_guarded = False
        self._writer_task: asyncio.Task[None] | None = None
        self._ticker_task: asyncio.Task[None] | None = None
        self._exit_task: asyncio.Task[None] | None = None
        self._helper_tasks: set[asyncio.Task[Any]] = set()
        self._stopping = False
        self._exiting = False
        self._dumb_mode = False
        self._dumb_output: Output | None = None
        self._dumb_reader: _DaemonLineReader | None = None
        self._seen_loop_errors: set[tuple[str, str]] = set()

        # Serialized scrollback print queue.
        self._print_queue: collections.deque[StyleAndTextTuples] = collections.deque()
        self._print_event: asyncio.Event | None = None
        self._print_idle: asyncio.Event | None = None
        self._ticker_wake: asyncio.Event | None = None

        # Input-readiness synchronization (used by tests to wait for each prompt).
        self._input_ready_turn = 0
        self._pending_input_ready = False
        self._input_ready_condition: asyncio.Condition | None = None
        self._finished = False

        self._layout, self._main_input_window, self._ask_window = self._build_layout()
        self._key_bindings = self._build_key_bindings()

    @property
    def columns(self) -> int:
        if self._app is not None:
            return self._app.output.get_size().columns
        return get_app_session().output.get_size().columns

    @property
    def is_busy(self) -> bool:
        """Whether a submitted turn or command is currently running."""
        return self._is_busy()

    @property
    def is_asking(self) -> bool:
        """Whether an isolated approval/edit/password prompt is currently open."""
        return self._pane is _Pane.ASK and self._ask is not None

    def notify_state_changed(self) -> None:
        """Wake the refresh ticker and request a redraw."""
        if self._ticker_wake is not None:
            self._ticker_wake.set()
        if self._app is not None and self._app.is_running:
            self._app.invalidate()

    def emit(self, fragments: StyleAndTextTuples) -> None:
        """Print `fragments` into scrollback above the live bottom chrome."""
        if (
            self._app is not None
            and self._app.is_running
            and self._print_event is not None
            and self._print_idle is not None
        ):
            if self._writer_task is not None and not self._writer_task.done():
                self._print_queue.append(fragments)
                self._print_idle.clear()
                self._print_event.set()
                return
            # Writer is dead while the app still owns the screen: route through
            # run_in_terminal so raw writes do not corrupt the live chrome.
            self._track_helper_task(
                asyncio.ensure_future(
                    run_in_terminal(
                        lambda: self._write_fragments(fragments), in_executor=False
                    )
                )
            )
            return
        self._write_fragments(fragments)

    async def flush_output(self, *, raise_on_error: bool = False) -> None:
        """Wait until all queued scrollback prints have been written to the terminal."""
        if self._writer_task is None or self._writer_task.done():
            while self._print_queue:
                try:
                    self._write_fragments(self._print_queue.popleft())
                except Exception as exc:  # noqa: BLE001
                    self._last_write_error = exc
            if self._print_idle is not None:
                self._print_idle.set()
        elif self._print_idle is not None:
            await self._print_idle.wait()
        if raise_on_error and self._last_write_error is not None:
            error = self._last_write_error
            self._last_write_error = None
            raise error

    async def wait_for_input(self, after_turn: int = 0) -> int:
        """Wait until the UI has rendered a new input-ready prompt past `after_turn`."""
        if self._input_ready_condition is None:
            self._input_ready_condition = asyncio.Condition()
        async with self._input_ready_condition:
            while self._input_ready_turn <= after_turn and not self._finished:
                await self._input_ready_condition.wait()
            return self._input_ready_turn

    async def ask(
        self,
        message: str,
        *,
        default: str = "",
        is_password: bool = False,
        guard_typeahead: bool = False,
    ) -> str:
        """Prompt in the isolated ask pane and return the entered line.

        Any keystrokes buffered before the pane opens are discarded (preserving POSIX
        CPR replies) so type-ahead from while the model was thinking cannot answer a
        prompt the operator has not seen. When `guard_typeahead` is True, keys other
        than Ctrl-C are ignored until a quiet period elapses after the pane is rendered.
        """
        if self._dumb_mode:
            return await self._ask_dumb(
                message,
                default=default,
                is_password=is_password,
                guard_typeahead=guard_typeahead,
            )
        if (
            self._stopping
            or self._exiting
            or self._app is None
            or self._loop is None
            or not self._app.is_running
        ):
            raise asyncio.CancelledError
        if self._ask_in_progress or self._ask is not None:
            raise RuntimeError("Another prompt is already active.")

        self._ask_in_progress = True
        try:
            try:
                await self.flush_output(raise_on_error=guard_typeahead)
            except Exception:  # noqa: BLE001 - refuse blind approval if details failed to print
                self.emit(
                    [
                        (
                            "class:error",
                            "Could not display the prompt details; cancelling call.",
                        )
                    ]
                )
                raise asyncio.CancelledError from None
            if self._stopping or self._exiting or not self._app.is_running:
                raise asyncio.CancelledError
            self._drain_pending_input()

            guard_seconds = self._approval_guard_seconds if guard_typeahead else 0.0
            request = _AskRequest(
                message=message,
                is_password=is_password,
                guard_seconds=guard_seconds,
                future=self._loop.create_future(),
                clipboard=DummyClipboard() if is_password else InMemoryClipboard(),
                rendered=False,
                ignore_until=float("inf") if guard_seconds > 0.0 else 0.0,
            )
            if is_password:
                self._clear_emacs_recording()

            self._ask = request
            self._ask_buffer.reset(Document(default, cursor_position=len(default)))
            self._pane = _Pane.ASK
            self._app.layout.focus(self._ask_window)
            self._arm_input_ready()
            self.notify_state_changed()

            try:
                return await request.future
            finally:
                self._ask_buffer.reset()
                if is_password:
                    self._clear_emacs_recording()
                self._ask = None
                self._pane = _Pane.MAIN
                if self._app is not None:
                    self._app.layout.focus(self._main_input_window)
                self.notify_state_changed()
        finally:
            self._ask_in_progress = False

    async def run(self) -> None:
        """Run the persistent inline application until `/exit`, Ctrl-D, or cancellation."""
        loop = asyncio.get_running_loop()
        self._loop = loop
        self._stopping = False
        self._exiting = False
        self._finished = False
        self._seen_loop_errors.clear()
        if self._input_ready_condition is None:
            self._input_ready_condition = asyncio.Condition()

        if is_dumb_terminal():
            await self._run_dumb(loop)
            return

        self._dumb_mode = False
        self._print_event = asyncio.Event()
        self._print_idle = asyncio.Event()
        self._print_idle.set()
        self._ticker_wake = asyncio.Event()

        app: Application[None] = Application(
            layout=self._layout,
            key_bindings=self._key_bindings,
            clipboard=DynamicClipboard(self._active_clipboard),
            style=self._style,
            color_depth=self._colour_depth,
            full_screen=False,
            erase_when_done=False,
            refresh_interval=None,
        )
        # prompt_toolkit postpones each redraw by up to 10 ms while other callbacks are
        # ready, re-queuing it through the loop's thread-safe wakeup. On Windows that
        # wakeup is itself a ready callback, so every redraw spun the CPU for the whole
        # 10 ms. Draw at once.
        app.max_render_postpone_time = None
        app.after_render += self._on_after_render
        app.key_processor.before_key_press += self._on_before_key_press
        app.key_processor.after_key_press += self._on_after_key_press
        self._app = app

        self._writer_task = loop.create_task(self._output_writer())
        self._ticker_task = loop.create_task(self._refresh_ticker())

        def on_pre_run() -> None:
            self._pending_input_ready = True

        # Keep stdout patching, loop exception redaction, and SIGINT routing active
        # through teardown so cleanup errors or a late Ctrl-C stay safe.
        with (
            patch_stdout(raw=True),
            self._scoped_exception_handler(loop),
            self._scoped_sigint_handler(loop),
        ):
            outer_cancel: asyncio.CancelledError | None = None
            try:
                try:
                    await app.run_async(
                        pre_run=on_pre_run,
                        set_exception_handler=False,
                        handle_sigint=False,
                    )
                except EOFError:
                    self._on_eof()
            except asyncio.CancelledError as exc:
                outer_cancel = exc
                raise
            finally:
                self._stopping = True
                try:
                    await self._cancel_active_turn(outer_cancel)
                finally:
                    try:
                        await self._stop_background_tasks()
                    finally:
                        app.after_render -= self._on_after_render
                        app.key_processor.before_key_press -= self._on_before_key_press
                        app.key_processor.after_key_press -= self._on_after_key_press
                        self._app = None
                        self._loop = None
                        self._finished = True
                        await self._signal_input_ready_waiters()

    async def _run_dumb(self, loop: asyncio.AbstractEventLoop) -> None:
        """Plain line-oriented fallback for `TERM=dumb` without escape sequences."""
        self._dumb_mode = True
        session_output = get_app_session().output
        self._dumb_output = (
            session_output
            if isinstance(session_output, PlainTextOutput)
            else PlainTextOutput(sys.stdout)
        )
        reader = _DaemonLineReader(loop)
        self._dumb_reader = reader
        current = asyncio.current_task()
        with (
            self._scoped_exception_handler(loop),
            self._scoped_sigint_handler(loop),
        ):
            outer_cancel: asyncio.CancelledError | None = None
            try:
                if self._is_banner_live():
                    self._write_fragments(self._banner_text())
                while not self._exiting:
                    self._input_ready_turn += 1
                    await self._signal_input_ready_waiters()
                    try:
                        raw_line = await self._read_dumb_line(
                            f"{self._symbols.prompt} "
                        )
                    except EOFError:
                        self._on_eof()
                        break
                    except KeyboardInterrupt:
                        continue
                    stripped = raw_line.strip()
                    if self._on_before_line is not None:
                        self._on_before_line(raw_line)

                    async def _run_dumb_line(text: str = stripped) -> bool:
                        return await self._on_line(text)

                    self._turn_started = True
                    dumb_task: asyncio.Task[bool] = loop.create_task(_run_dumb_line())
                    self._turn_task = dumb_task
                    try:
                        should_continue = await dumb_task
                    except asyncio.CancelledError:
                        if self._stopping or (
                            current is not None and current.cancelling() > 0
                        ):
                            raise
                        self._write_fragments([("class:hint", "Interrupted.")])
                        should_continue = True
                    finally:
                        self._turn_task = None
                    if not should_continue:
                        break
            except asyncio.CancelledError as exc:
                outer_cancel = exc
                raise
            finally:
                self._stopping = True
                try:
                    await self._cancel_active_turn(outer_cancel)
                finally:
                    reader.close()
                    self._dumb_reader = None
                    self._dumb_output = None
                    self._dumb_mode = False
                    self._loop = None
                    self._finished = True
                    await self._signal_input_ready_waiters()

    async def _read_dumb_line(self, prompt_text: str) -> str:
        assert self._dumb_output is not None
        assert self._dumb_reader is not None
        self._dumb_output.write(escape_text(prompt_text))
        self._dumb_output.flush()
        return await self._dumb_reader.readline()

    async def _ask_dumb(
        self,
        message: str,
        *,
        default: str = "",
        is_password: bool = False,
        guard_typeahead: bool = False,
    ) -> str:
        if self._stopping or self._exiting:
            raise asyncio.CancelledError
        if guard_typeahead:
            # TERM=dumb cannot put stdin into raw mode or drain/guard type-ahead, so
            # refuse interactive tool approvals instead of letting buffered input pass.
            self._write_fragments(
                [
                    (
                        "class:error",
                        "Cannot safely confirm tool calls on a dumb terminal "
                        "(TERM=dumb); cancelling call.",
                    )
                ]
            )
            raise asyncio.CancelledError
        if is_password:
            self._write_fragments(
                [
                    (
                        "class:error",
                        "Cannot safely prompt for a password on a dumb terminal "
                        "(TERM=dumb); cancelling command.",
                    )
                ]
            )
            raise asyncio.CancelledError
        prompt_text = f"{message}[{default}] " if default else message
        try:
            answer = await self._read_dumb_line(prompt_text)
        except KeyboardInterrupt, EOFError:
            raise asyncio.CancelledError from None
        return answer if answer or not default else default

    def _build_layout(self) -> tuple[Layout, Window, Window]:
        banner_window = ConditionalContainer(
            Window(
                FormattedTextControl(lambda: _escape(self._banner_text())),
                dont_extend_height=True,
                wrap_lines=True,
            ),
            filter=Condition(self._show_banner),
        )
        working_window = ConditionalContainer(
            Window(
                FormattedTextControl(lambda: _escape(self._get_working_line())),
                dont_extend_height=True,
            ),
            filter=Condition(self._show_working) & ~is_done,
        )
        rule_window = ConditionalContainer(
            Window(
                FormattedTextControl(self._rule_text),
                height=1,
            ),
            filter=~is_done,
        )
        main_input_window = Window(
            BufferControl(
                buffer=self._input_buffer,
                input_processors=[
                    BeforeInput(lambda: [("class:prompt", f"{self._symbols.prompt} ")])
                ],
            ),
            height=self._main_input_height,
            dont_extend_height=True,
            wrap_lines=True,
        )
        main_pane = ConditionalContainer(
            main_input_window,
            filter=Condition(lambda: self._pane is _Pane.MAIN) & ~is_done,
        )

        ask_processors: list[Processor] = [
            # PasswordProcessor must run before BeforeInput so it masks only the typed
            # password and not the prompt label itself.
            ConditionalProcessor(
                PasswordProcessor(),
                filter=Condition(self._is_ask_password),
            ),
            BeforeInput(lambda: _escape([("", self._ask_message)])),
        ]
        ask_window = Window(
            BufferControl(
                buffer=self._ask_buffer,
                input_processors=ask_processors,
            ),
            dont_extend_height=True,
            wrap_lines=True,
        )
        ask_pane = ConditionalContainer(
            ask_window,
            filter=Condition(lambda: self._pane is _Pane.ASK) & ~is_done,
        )
        status_window = ConditionalContainer(
            Window(
                FormattedTextControl(lambda: _escape(self._status_bar())),
                style="class:bottom-toolbar",
                dont_extend_height=True,
            ),
            filter=~is_done,
        )
        root = FloatContainer(
            content=HSplit(
                [
                    banner_window,
                    working_window,
                    rule_window,
                    main_pane,
                    ask_pane,
                    status_window,
                ]
            ),
            floats=[
                Float(
                    xcursor=True,
                    ycursor=True,
                    transparent=True,
                    content=CompletionsMenu(
                        max_height=_COMPLETION_MENU_MAX_ROWS,
                        scroll_offset=1,
                        extra_filter=has_focus(self._input_buffer) & ~is_done,
                    ),
                ),
            ],
        )
        layout = Layout(root, focused_element=main_input_window)
        return layout, main_input_window, ask_window

    def _main_input_height(self) -> Dimension:
        # Reserve rows beneath the input line while slash completions are open so the
        # floating CompletionsMenu has vertical space to render above the status bar.
        if (
            self._pane is _Pane.MAIN
            and self._app is not None
            and not self._app.is_done
            and self._input_buffer.complete_state is not None
            and self._input_buffer.complete_state.completions
        ):
            count = len(self._input_buffer.complete_state.completions)
            return Dimension(min=min(count, _COMPLETION_MENU_MAX_ROWS) + 1)
        return Dimension()

    def _build_key_bindings(self) -> KeyBindings:
        kb = KeyBindings()
        main_focused = has_focus(self._input_buffer)
        ask_focused = has_focus(self._ask_buffer)
        not_busy = Condition(lambda: not self._is_busy() and not self._exiting)
        main_empty = Condition(lambda: not self._input_buffer.text)
        ask_empty = Condition(lambda: not self._ask_buffer.text)
        ask_guarded = Condition(self._is_ask_guarded)
        ask_password = Condition(self._is_ask_password)

        @kb.add("enter", filter=main_focused & not_busy)
        def _submit_main(event: KeyPressEvent) -> None:
            text = self._input_buffer.text
            if text.strip():
                self._input_buffer.append_to_history()
            self._input_buffer.reset()
            self._start_turn(text)

        @kb.add("enter", filter=main_focused & ~not_busy)
        def _ignore_enter_while_busy(event: KeyPressEvent) -> None:
            # Keep any draft intact during a model turn without submitting it.
            return

        @kb.add("enter", filter=ask_focused & ~ask_guarded)
        def _submit_ask(event: KeyPressEvent) -> None:
            if self._ask is not None and not self._ask.future.done():
                self._ask.future.set_result(self._ask_buffer.text)

        @kb.add("enter", filter=ask_focused & ask_guarded)
        def _ignore_enter_during_guard(event: KeyPressEvent) -> None:
            return

        @kb.add("c-c", eager=True)
        def _interrupt(event: KeyPressEvent) -> None:
            self._handle_interrupt()

        @kb.add("c-d", filter=main_focused & not_busy & main_empty)
        def _eof_main(event: KeyPressEvent) -> None:
            self._on_eof()
            self._request_exit()

        @kb.add("c-d", filter=ask_focused & ask_empty & ~ask_guarded)
        def _eof_ask(event: KeyPressEvent) -> None:
            if self._ask is not None and not self._ask.future.done():
                self._ask.future.cancel()

        @kb.add("c-d", filter=ask_focused & ask_guarded)
        def _ignore_eof_during_guard(event: KeyPressEvent) -> None:
            return

        # Never allow Emacs keyboard-macro recording or replay while entering passwords.
        for sequence in (("c-x", "("), ("c-x", ")"), ("c-x", "e")):

            @kb.add(*sequence, filter=ask_focused & ask_password)
            def _ignore_macro_in_password(event: KeyPressEvent) -> None:
                return

        return kb

    def _active_clipboard(self) -> Clipboard:
        if self._pane is _Pane.ASK and self._ask is not None:
            return self._ask.clipboard
        return self._main_clipboard

    def _clear_emacs_recording(self) -> None:
        if self._app is None:
            return
        self._app.emacs_state.current_recording = None
        self._app.emacs_state.macro = []

    @property
    def _ask_message(self) -> str:
        return self._ask.message if self._ask is not None else ""

    def _is_ask_password(self) -> bool:
        return self._ask is not None and self._ask.is_password

    def _show_banner(self) -> bool:
        return self._is_banner_live()

    def _show_working(self) -> bool:
        return self._pane is _Pane.MAIN and self._is_working_active()

    def _get_working_line(self) -> StyleAndTextTuples:
        return self._working_line(self.columns)

    def _rule_text(self) -> StyleAndTextTuples:
        # One column short: a full-width line wraps in some terminals.
        width = max(self.columns - 1, 1)
        return [("class:rule", self._symbols.rule * width)]

    def _is_busy(self) -> bool:
        return self._turn_task is not None and not self._turn_task.done()

    def _is_main_read_only(self) -> bool:
        return self._exiting or (self._is_busy() and not self._allow_draft)

    def _is_ask_guarded(self) -> bool:
        if self._pane is not _Pane.ASK or self._ask is None:
            return False
        if self._ask.guard_seconds <= 0.0:
            return False
        if not self._ask.rendered:
            return True
        return self._clock() < self._ask.ignore_until

    def _on_before_key_press(self, key_processor: Any) -> None:
        self._key_arrived_while_guarded = self._is_ask_guarded()

    def _on_after_key_press(self, key_processor: Any) -> None:
        """Extend the approval quiet period whenever a non-Ctrl-C key was ignored."""
        if not self._key_arrived_while_guarded:
            return
        self._key_arrived_while_guarded = False
        if (
            self._pane is _Pane.ASK
            and self._ask is not None
            and not self._ask.future.done()
            and self._ask.rendered
            and self._ask.guard_seconds > 0.0
        ):
            self._ask.ignore_until = self._clock() + self._ask.guard_seconds

    def _handle_interrupt(self) -> None:
        if self._ask is not None and not self._ask.future.done():
            self._ask.future.cancel()
            return
        if self._turn_task is not None and not self._turn_task.done():
            cancelled_before_start = not self._turn_started
            self._turn_task.cancel()
            if cancelled_before_start and not self._stopping:
                self._turn_task = None
                self._allow_draft = True
                self.emit([("class:hint", "Interrupted.")])
                self._arm_input_ready()
                self.notify_state_changed()
            return
        self._input_buffer.reset()
        self.notify_state_changed()

    def _start_turn(self, raw_line: str) -> None:
        if self._loop is None or self._exiting:
            return
        stripped = raw_line.strip()
        is_exit_command = stripped.partition(" ")[0] == "/exit"

        # Capture and commit the startup banner to scrollback once the first non-exit
        # line is accepted; on /exit, keep the banner rendered on the final frame.
        if self._is_banner_live() and not is_exit_command:
            self.emit(self._banner_text())
        if stripped and not is_exit_command:
            self.emit([("class:prompt", f"{self._symbols.prompt} "), ("", stripped)])
        if self._on_before_line is not None:
            self._on_before_line(raw_line)

        # Allow drafting only during model turns, not during slash commands (which may
        # open a password prompt such as `/connect user@host`).
        self._allow_draft = not stripped.startswith("/")
        self._turn_started = False
        self._turn_task = self._loop.create_task(self._run_turn(stripped))
        self.notify_state_changed()

    async def _run_turn(self, line: str) -> None:
        self._turn_started = True
        current = asyncio.current_task()
        should_continue = True
        try:
            should_continue = await self._on_line(line)
        except asyncio.CancelledError:
            if self._stopping:
                raise
            self.emit([("class:hint", "Interrupted.")])
            should_continue = True
        finally:
            try:
                if not self._stopping:
                    await self.flush_output()
            except asyncio.CancelledError:
                if self._stopping:
                    raise
            finally:
                if self._turn_task is current:
                    self._turn_task = None
                self._allow_draft = True
                self.notify_state_changed()

        if not should_continue:
            self._request_exit()
            return
        self._arm_input_ready()
        self.notify_state_changed()

    def _request_exit(self) -> None:
        if self._exiting:
            return
        self._exiting = True
        if self._loop is None:
            self._exit_app()
            return
        self._exit_task = self._loop.create_task(self._flush_and_exit())

    async def _flush_and_exit(self) -> None:
        await self.flush_output()
        self._exit_app()

    def _exit_app(self) -> None:
        if self._app is not None and not self._app.is_done:
            self._app.exit()

    def _drain_pending_input(self) -> None:
        """Discard queued keystrokes while preserving POSIX CPR responses."""
        if self._app is None:
            return
        # Read input_queue directly because KeyProcessor.empty_queue() strips CPRs.
        drained: list[KeyPress] = list(self._app.key_processor.input_queue)
        drained.extend(get_typeahead(self._app.input))
        if not self._app.input.closed:
            for _ in range(_MAX_INPUT_DRAIN_READS):
                keys = self._app.input.read_keys()
                if not keys:
                    break
                drained.extend(keys)
            drained.extend(self._app.input.flush_keys())

        # Also drop any partial escape sequence or numeric prefix argument.
        self._app.key_processor.reset()

        cpr_keys = [key for key in drained if key.key == Keys.CPRResponse]
        if cpr_keys:
            self._app.key_processor.feed_multiple(cpr_keys)
            self._app.key_processor.process_keys()

    def _arm_input_ready(self) -> None:
        self._pending_input_ready = True

    def _on_after_render(self, app: Application[None]) -> None:
        if self._pane is _Pane.ASK and self._ask is not None and not self._ask.rendered:
            self._ask.rendered = True
            self._ask.ignore_until = (
                self._clock() + self._ask.guard_seconds
                if self._ask.guard_seconds > 0.0
                else 0.0
            )
        if not self._pending_input_ready:
            return
        self._pending_input_ready = False
        self._input_ready_turn += 1
        if self._loop is not None and not self._loop.is_closed():
            self._track_helper_task(
                self._loop.create_task(self._signal_input_ready_waiters())
            )

    def _track_helper_task(self, task: asyncio.Task[Any]) -> None:
        self._helper_tasks.add(task)
        task.add_done_callback(self._helper_tasks.discard)

    async def _signal_input_ready_waiters(self) -> None:
        if self._input_ready_condition is None:
            return
        async with self._input_ready_condition:
            self._input_ready_condition.notify_all()

    async def _output_writer(self) -> None:
        assert self._print_event is not None
        assert self._print_idle is not None
        try:
            while True:
                await self._print_event.wait()
                self._print_event.clear()
                try:
                    while self._print_queue:
                        batch: list[StyleAndTextTuples] = []
                        while self._print_queue:
                            batch.append(self._print_queue.popleft())
                        try:
                            await self._write_batch(batch)
                            self._last_write_error = None
                        except Exception as exc:  # noqa: BLE001 - keep writer alive; never hang flush_output
                            self._last_write_error = exc
                finally:
                    if not self._print_queue:
                        self._print_idle.set()
        finally:
            self._print_idle.set()

    async def _write_batch(self, batch: list[StyleAndTextTuples]) -> None:
        def write_all() -> None:
            for fragments in batch:
                self._write_fragments(fragments)

        if self._app is not None and self._app.is_running:
            await run_in_terminal(write_all, in_executor=False)
        else:
            write_all()

    def _write_fragments(self, fragments: StyleAndTextTuples) -> None:
        if self._dumb_output is not None:
            output = self._dumb_output
        elif self._app is not None:
            output = self._app.output
        else:
            output = get_app_session().output
        render_formatted_text(
            output,
            FormattedText([*_escape(fragments), ("", "\n")]),
            self._style,
            color_depth=self._colour_depth,
        )

    async def _refresh_ticker(self) -> None:
        assert self._ticker_wake is not None
        while True:
            self._ticker_wake.clear()
            interval = self._refresh_interval()
            if interval is None:
                await self._ticker_wake.wait()
                continue
            try:
                await asyncio.wait_for(self._ticker_wake.wait(), timeout=interval)
            except TimeoutError:
                pass
            if self._app is not None and self._app.is_running:
                self._app.invalidate()

    async def _cancel_active_turn(
        self, outer_cancel: asyncio.CancelledError | None
    ) -> None:
        if self._ask is not None and not self._ask.future.done():
            self._ask.future.cancel()
        task = self._turn_task
        if task is None:
            return
        if not task.done():
            task.cancel()
        results = await asyncio.gather(task, return_exceptions=True)
        if outer_cancel is not None and isinstance(results[0], Exception):
            outer_cancel.add_note(f"Active command cleanup also failed: {results[0]}")
        self._turn_task = None

    async def _stop_background_tasks(self) -> None:
        for task in (self._exit_task, self._ticker_task, self._writer_task):
            if task is not None and not task.done():
                task.cancel()
        tasks_to_await = [
            task
            for task in (
                self._exit_task,
                self._ticker_task,
                self._writer_task,
                *self._helper_tasks,
            )
            if task is not None
        ]
        if tasks_to_await:
            await asyncio.gather(*tasks_to_await, return_exceptions=True)
        self._exit_task = None
        self._ticker_task = None
        self._writer_task = None
        self._helper_tasks.clear()

        while self._print_queue:
            self._write_fragments(self._print_queue.popleft())

    @contextlib.contextmanager
    def _scoped_exception_handler(
        self, loop: asyncio.AbstractEventLoop
    ) -> Generator[None]:
        """Catch unhandled loop exceptions without printing messages or flooding."""
        previous = loop.get_exception_handler()

        def handle_exception(
            event_loop: asyncio.AbstractEventLoop, context: dict[str, Any]
        ) -> None:
            exc = context.get("exception")
            if isinstance(exc, BaseException):
                type_name = type(exc).__name__
                location = _exception_location(exc)
            else:
                type_name = "EventLoopError"
                location = ""
            key = (type_name, location)
            if key in self._seen_loop_errors:
                return
            self._seen_loop_errors.add(key)
            suffix = f" ({location})" if location else ""
            self.emit([("class:error", f"Unexpected {type_name}{suffix}.")])

        loop.set_exception_handler(handle_exception)
        try:
            yield
        finally:
            loop.set_exception_handler(previous)

    @contextlib.contextmanager
    def _scoped_sigint_handler(
        self, loop: asyncio.AbstractEventLoop
    ) -> Generator[None]:
        """Route OS SIGINT (including Windows cooked-mode windows) to `_handle_interrupt`."""
        previous = signal.getsignal(signal.SIGINT)
        if (
            threading.current_thread() is not threading.main_thread()
            or previous is None
        ):
            yield
            return

        def on_sigint(signal_number: int, frame: FrameType | None) -> None:
            if not loop.is_closed():
                loop.call_soon_threadsafe(self._handle_interrupt)

        signal.signal(signal.SIGINT, on_sigint)
        try:
            yield
        finally:
            signal.signal(signal.SIGINT, previous)


# Applied wherever the UI draws text, so that no caller has to escape it.
def _escape(fragments: StyleAndTextTuples) -> StyleAndTextTuples:
    return [(style, escape_text(text)) for style, text, *_ in fragments]


def _exception_location(exc: BaseException) -> str:
    """Return `filename:lineno` for the innermost traceback frame, never the message."""
    frames = traceback.extract_tb(exc.__traceback__)
    if not frames:
        return ""
    last = frames[-1]
    return f"{pathlib.Path(last.filename).name}:{last.lineno}"


class _DaemonLineReader:
    """Single daemon-thread reader for `TERM=dumb` so cancellation never blocks exit."""

    def __init__(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop
        self._closed = False
        self._request = threading.Event()
        self._waiter: asyncio.Future[str] | None = None
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    async def readline(self) -> str:
        if self._closed:
            raise EOFError
        future: asyncio.Future[str] = self._loop.create_future()
        self._waiter = future
        self._request.set()
        try:
            return await future
        finally:
            if self._waiter is future:
                self._waiter = None

    def close(self) -> None:
        self._closed = True
        if self._waiter is not None and not self._waiter.done():
            self._waiter.cancel()
        self._request.set()

    def _run(self) -> None:
        while not self._closed:
            self._request.wait()
            self._request.clear()
            if self._closed:
                return
            try:
                line = sys.stdin.readline()
            except BaseException as exc:  # noqa: BLE001
                self._deliver(None, exc)
                return
            if line == "":
                self._deliver(None, EOFError())
                return
            self._deliver(line.rstrip("\r\n"), None)

    def _deliver(self, line: str | None, error: BaseException | None) -> None:
        def settle() -> None:
            waiter = self._waiter
            if waiter is None or waiter.done():
                return
            if error is not None:
                waiter.set_exception(error)
            else:
                waiter.set_result(line or "")

        try:
            self._loop.call_soon_threadsafe(settle)
        except RuntimeError:
            pass
