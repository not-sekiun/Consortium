import pytest

from consortium.harness.ui.terminal import ASCII_SYMBOLS, UNICODE_SYMBOLS
from consortium.harness.ui.working import (
    WorkingIndicator,
    format_elapsed,
    spinner_frame,
)


@pytest.fixture(autouse=True)
def _capable_terminal(monkeypatch):
    monkeypatch.setenv("TERM", "xterm-256color")


class _Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


def _indicator(
    clock: _Clock,
    symbols=UNICODE_SYMBOLS,
    on_change=None,
) -> WorkingIndicator:
    return WorkingIndicator(symbols, clock=clock, on_change=on_change)


def _text(indicator: WorkingIndicator, columns: int | None = None) -> str:
    return "".join(fragment[1] for fragment in indicator.line(columns=columns))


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


def test_the_line_shows_the_label_and_the_time_since_it_started():
    clock = _Clock()
    indicator = _indicator(clock)
    with indicator.shown("Thinking"):
        clock.now += 65
        assert "Thinking… 1m 05s · Ctrl-C to interrupt" in _text(indicator)


def test_a_terminal_without_unicode_gets_an_ascii_line():
    clock = _Clock()
    indicator = _indicator(clock, ASCII_SYMBOLS)
    indicator.start("Thinking")
    try:
        text = _text(indicator)
    finally:
        indicator.stop()
    assert text.isascii()
    assert "Thinking... 0s | Ctrl-C to interrupt" in text


def test_it_is_active_until_stopped():
    changes: list[bool] = []
    indicator = _indicator(_Clock(), on_change=lambda: changes.append(indicator.active))
    with indicator.shown("Thinking"):
        assert indicator.running
        assert indicator.active
        assert "Thinking…" in _text(indicator)
    assert not indicator.running
    assert not indicator.active
    assert _text(indicator) == ""
    assert changes == [True, False]


def test_it_is_hidden_while_paused_but_keeps_counting():
    clock = _Clock()
    indicator = _indicator(clock)
    with indicator.shown("Thinking"):
        assert "Thinking…" in _text(indicator)
        with indicator.paused():
            assert indicator.running
            assert not indicator.active
            assert _text(indicator) == ""
            clock.now += 4
        assert indicator.active
        assert "Thinking… 4s" in _text(indicator)


def test_a_new_label_keeps_the_timer():
    clock = _Clock()
    indicator = _indicator(clock)
    with indicator.shown("Waiting"):
        clock.now += 3
        indicator.start("Thinking")
        assert "Thinking… 3s" in _text(indicator)


def test_a_narrow_terminal_drops_the_hint_then_the_line():
    indicator = _indicator(_Clock())
    with indicator.shown("Thinking"):
        narrow = _text(indicator, columns=20)
        assert "Thinking…" in narrow
        assert "Ctrl-C" not in narrow
        assert _text(indicator, columns=5) == ""


def test_a_dumb_terminal_stays_inactive(monkeypatch):
    monkeypatch.setenv("TERM", "dumb")
    indicator = _indicator(_Clock())
    with indicator.shown("Thinking"):
        assert not indicator.running
        assert not indicator.active
        assert _text(indicator) == ""
