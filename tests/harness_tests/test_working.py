import asyncio
import io

import pytest
from prompt_toolkit.application import create_app_session
from prompt_toolkit.data_structures import Size
from prompt_toolkit.output.plain_text import PlainTextOutput
from prompt_toolkit.styles import Style

from consortium.harness.terminal import ASCII_SYMBOLS, UNICODE_SYMBOLS
from consortium.harness.working import (
    WorkingIndicator,
    format_elapsed,
    spinner_frame,
)

pytestmark = pytest.mark.anyio


@pytest.fixture(autouse=True)
def _capable_terminal(monkeypatch):
    monkeypatch.setenv("TERM", "xterm-256color")


class _Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


class _NarrowOutput(PlainTextOutput):
    def __init__(self, stdout: io.StringIO, columns: int) -> None:
        super().__init__(stdout)
        self._columns = columns

    def get_size(self) -> Size:
        return Size(rows=24, columns=self._columns)


def _indicator(clock: _Clock, symbols=UNICODE_SYMBOLS) -> WorkingIndicator:
    return WorkingIndicator(symbols, Style([]), None, clock=clock)


def _text(indicator: WorkingIndicator) -> str:
    return "".join(text for _, text in indicator.line())


async def _frame() -> None:
    await asyncio.sleep(0.15)


@pytest.mark.parametrize(
    ("seconds", "shown"),
    [(0, "0s"), (7.9, "7s"), (59, "59s"), (125, "2m 05s"), (3720, "1h 02m")],
)
def test_elapsed_time_is_shown_in_its_largest_units(seconds, shown):
    assert format_elapsed(seconds) == shown


def test_the_spinner_follows_the_clock():
    frames = UNICODE_SYMBOLS.spinner
    assert spinner_frame(frames, 0.0) == frames[0]
    assert spinner_frame(frames, 0.25) == frames[2]
    assert spinner_frame(frames, len(frames) / 10) == frames[0]


async def test_the_line_shows_the_label_and_the_time_since_it_started():
    clock = _Clock()
    indicator = _indicator(clock)
    with create_app_session(output=PlainTextOutput(io.StringIO())):
        with indicator.shown("Thinking"):
            clock.now += 65
            assert "Thinking… 1m 05s · Ctrl-C to interrupt" in _text(indicator)


async def test_a_terminal_without_unicode_gets_an_ascii_line():
    clock = _Clock()
    indicator = _indicator(clock, ASCII_SYMBOLS)
    indicator.start("Thinking")
    try:
        text = _text(indicator)
    finally:
        indicator.stop()
    assert text.isascii()
    assert "Thinking... 0s | Ctrl-C to interrupt" in text


async def test_it_is_drawn_until_stopped():
    output = io.StringIO()
    indicator = _indicator(_Clock())
    with create_app_session(output=PlainTextOutput(output)):
        with indicator.shown("Thinking"):
            await _frame()
            assert indicator.running
            assert "Thinking…" in output.getvalue()
        assert not indicator.running
        drawn = output.getvalue()
        await _frame()
    assert output.getvalue() == drawn


async def test_it_is_not_drawn_while_paused():
    output = io.StringIO()
    indicator = _indicator(_Clock())
    with create_app_session(output=PlainTextOutput(output)):
        with indicator.shown("Thinking"):
            await _frame()
            with indicator.paused():
                paused_at = len(output.getvalue())
                await _frame()
                assert output.getvalue()[paused_at:] == ""
            await _frame()
            assert "Thinking…" in output.getvalue()[paused_at:]


async def test_a_new_label_keeps_the_timer():
    clock = _Clock()
    indicator = _indicator(clock)
    with create_app_session(output=PlainTextOutput(io.StringIO())):
        with indicator.shown("Waiting"):
            clock.now += 3
            indicator.start("Thinking")
            assert "Thinking… 3s" in _text(indicator)


async def test_a_narrow_terminal_drops_the_hint_then_the_line():
    output = io.StringIO()
    indicator = _indicator(_Clock())
    with create_app_session(output=_NarrowOutput(output, columns=20)):
        with indicator.shown("Thinking"):
            await _frame()
    assert "Thinking…" in output.getvalue()
    assert "Ctrl-C" not in output.getvalue()

    output = io.StringIO()
    with create_app_session(output=_NarrowOutput(output, columns=5)):
        with indicator.shown("Thinking"):
            await _frame()
    assert output.getvalue() == ""


async def test_a_dumb_terminal_is_not_drawn_on(monkeypatch):
    monkeypatch.setenv("TERM", "dumb")
    output = io.StringIO()
    indicator = _indicator(_Clock())
    with create_app_session(output=PlainTextOutput(output)):
        with indicator.shown("Thinking"):
            await _frame()
            assert not indicator.running
    assert output.getvalue() == ""
