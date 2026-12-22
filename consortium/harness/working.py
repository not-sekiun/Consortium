"""The line that shows the harness is busy while nothing else is on screen.

While the model answers, the prompt is gone and nothing reads the terminal, so without
it the harness would look hung. It draws a spinner, what is being waited for and how
long it has taken, on the line below the last output, and rubs itself out before
anything else is printed there. It draws with the symbols and colours the terminal
supports, and not at all on a terminal that cannot move the cursor (TERM=dumb).
"""

import asyncio
import contextlib
import time
from collections.abc import Callable, Iterator

from prompt_toolkit import print_formatted_text
from prompt_toolkit.application import get_app_session
from prompt_toolkit.formatted_text import (
    FormattedText,
    StyleAndTextTuples,
    fragment_list_width,
)
from prompt_toolkit.output import ColorDepth
from prompt_toolkit.styles import BaseStyle
from prompt_toolkit.utils import is_dumb_terminal

from consortium.harness.terminal import Symbols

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
    """A spinner with a label and a timer, redrawn in place until it is stopped.

    `clear()` rubs it out before other output; it comes back on its next frame unless
    `paused()`, as while a question is asked at a prompt of its own.
    """

    def __init__(
        self,
        symbols: Symbols,
        style: BaseStyle,
        colour_depth: ColorDepth | None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._symbols = symbols
        self._style = style
        self._colour_depth = colour_depth
        self._clock = clock
        self._label = ""
        self._started = 0.0
        self._task: asyncio.Task[None] | None = None
        self._paused = 0
        self._drawn = False

    @property
    def running(self) -> bool:
        return self._task is not None

    @contextlib.contextmanager
    def shown(self, label: str) -> Iterator[None]:
        """Show the indicator for the block, with the time counted from its start."""
        self.start(label)
        try:
            yield
        finally:
            self.stop()

    def start(self, label: str) -> None:
        """Start showing the indicator, or, if it is showing, change its label."""
        self._label = label
        if self._task is not None:
            return
        self._started = self._clock()
        if is_dumb_terminal():
            return
        self._task = asyncio.get_running_loop().create_task(self._animate())

    def stop(self) -> None:
        """Stop and rub out the indicator."""
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
        self.clear()

    @contextlib.contextmanager
    def paused(self) -> Iterator[None]:
        """Hide the indicator for the block; the timer keeps counting."""
        self.clear()
        self._paused += 1
        try:
            yield
        finally:
            self._paused -= 1

    def clear(self) -> None:
        """Rub the indicator out, leaving the cursor where the line began."""
        if not self._drawn:
            return
        self._drawn = False
        output = get_app_session().output
        output.write_raw("\r")
        output.erase_end_of_line()
        output.show_cursor()
        output.flush()

    def line(self) -> StyleAndTextTuples:
        """What the indicator shows now."""
        frame = spinner_frame(self._symbols.spinner, self._clock())
        elapsed = format_elapsed(self._clock() - self._started)
        separator = f" {self._symbols.separator} "
        return [
            ("class:working", f"{frame} {self._label}{self._symbols.ellipsis}"),
            ("class:working.hint", f" {elapsed}{separator}Ctrl-C to interrupt"),
        ]

    async def _animate(self) -> None:
        while True:
            if not self._paused:
                self._draw()
            await asyncio.sleep(1 / SPINNER_FRAMES_PER_SECOND)

    def _draw(self) -> None:
        output = get_app_session().output
        fragments = self.line()
        # Kept inside the width, one column short: a line that wraps could not be
        # rubbed out from its start.
        columns = output.get_size().columns
        if fragment_list_width(fragments) >= columns:
            fragments = fragments[:1]
            if fragment_list_width(fragments) >= columns:
                self.clear()
                return
        output.hide_cursor()
        output.write_raw("\r")
        print_formatted_text(
            FormattedText(fragments),
            end="",
            style=self._style,
            color_depth=self._colour_depth,
            output=output,
        )
        output.erase_end_of_line()
        output.flush()
        self._drawn = True
