"""The status line that shows the harness is busy while a turn runs.

While the model answers or loads, the UI renders a spinner, what is being waited for,
and how long it has taken above the prompt rule. This module tracks the active label,
pause depth, and elapsed timer, and formats the line for the terminal width; the
persistent terminal application owns all screen drawing.
"""

import contextlib
import time
from collections.abc import Callable, Generator

from prompt_toolkit.formatted_text import StyleAndTextTuples, fragment_list_width
from prompt_toolkit.utils import is_dumb_terminal

from consortium.harness.ui.terminal import Symbols

SPINNER_FRAMES_PER_SECOND = 10


def spinner_frame(frames: str, now: float) -> str:
    """The spinner's frame at `now` (a monotonic time).

    It follows the clock, so it turns at one speed however often it is drawn.
    """
    return frames[int(now * SPINNER_FRAMES_PER_SECOND) % len(frames)]


def format_elapsed(seconds: float) -> str:
    """A duration as the indicator shows it: ``7s``, ``2m 05s`` or ``1h 02m``."""
    whole = int(seconds)
    if whole < 60:
        return f"{whole}s"
    minutes, seconds_part = divmod(whole, 60)
    if minutes < 60:
        return f"{minutes}m {seconds_part:02d}s"
    hours, minutes_part = divmod(minutes, 60)
    return f"{hours}h {minutes_part:02d}m"


class WorkingIndicator:
    """Tracks a busy label and elapsed timer, and formats the working status line.

    Calling `start()` again while already running updates the label without resetting
    the timer. `paused()` temporarily hides the line (for example while a review prompt
    is shown) while keeping the elapsed timer running. On a dumb terminal (`TERM=dumb`)
    the indicator stays inactive.
    """

    def __init__(
        self,
        symbols: Symbols,
        clock: Callable[[], float] = time.monotonic,
        on_change: Callable[[], None] | None = None,
    ) -> None:
        self._symbols = symbols
        self._clock = clock
        self._on_change = on_change
        self._label = ""
        self._started = 0.0
        self._running = False
        self._paused = 0

    @property
    def running(self) -> bool:
        """Whether work is currently tracked (even while paused)."""
        return self._running

    @property
    def active(self) -> bool:
        """Whether the working status line should be rendered right now."""
        return self._running and self._paused == 0

    @contextlib.contextmanager
    def shown(self, label: str) -> Generator[None]:
        """Track work under `label` for the block, timing from its start."""
        self.start(label)
        try:
            yield
        finally:
            self.stop()

    def start(self, label: str) -> None:
        """Start tracking work, or update the label while keeping the timer."""
        self._label = label
        if is_dumb_terminal():
            return
        if not self._running:
            self._started = self._clock()
            self._running = True
        self._notify()

    def stop(self) -> None:
        """Stop tracking work."""
        if not self._running:
            return
        self._running = False
        self._notify()

    @contextlib.contextmanager
    def paused(self) -> Generator[None]:
        """Hide the status line for the block while the elapsed timer keeps counting."""
        self._paused += 1
        self._notify()
        try:
            yield
        finally:
            self._paused -= 1
            self._notify()

    def line(self, columns: int | None = None) -> StyleAndTextTuples:
        """The formatted status line right now, trimmed to fit `columns` if given."""
        if not self.active:
            return []
        now = self._clock()
        frame = spinner_frame(self._symbols.spinner, now)
        elapsed = format_elapsed(max(0.0, now - self._started))
        separator = f" {self._symbols.separator} "
        fragments: StyleAndTextTuples = [
            ("class:working", f"{frame} {self._label}{self._symbols.ellipsis}"),
            ("class:working.hint", f" {elapsed}{separator}Ctrl-C to interrupt"),
        ]
        if columns is not None and fragment_list_width(fragments) >= columns:
            fragments = fragments[:1]
            if fragment_list_width(fragments) >= columns:
                return []
        return fragments

    def _notify(self) -> None:
        if self._on_change is not None:
            self._on_change()
