import pytest
from prompt_toolkit.output import ColorDepth
from rich.console import Console

from consortium.harness.ui.terminal import (
    ASCII_SYMBOLS,
    UNICODE_SYMBOLS,
    TerminalSupport,
    TerminalTheme,
    detect_terminal,
    parse_theme_reply,
)

_FULL = TerminalSupport(colour_system="truecolor", unicode=True)
_THEME = TerminalTheme(
    foreground=(204, 204, 204),
    background=(12, 12, 12),
    blue=(0, 55, 218),
    bright_blue=(59, 120, 255),
    yellow=(193, 156, 0),
    bright_yellow=(249, 241, 165),
)
_THEME_REPLY = (
    "\x1b]10;rgb:cccc/cccc/cccc\x1b\\"
    "\x1b]11;rgb:0c0c/0c0c/0c0c\x07"
    "\x1b]4;3;rgb:c1c1/9c9c/0000\x1b\\"
    "\x1b]4;4;rgb:00/37/da\x1b\\"
    "\x1b]4;11;rgb:f9f9/f1f1/a5a5\x1b\\"
    "\x1b]4;12;rgb:3b3b/7878/ffff\x1b\\"
    "\x1b[?61;6;7;22;23;24;28;32;42c"
)


@pytest.mark.parametrize(
    ("env", "is_windows", "encoding", "unicode"),
    [
        ({"WT_SESSION": "1"}, True, "utf-8", True),
        ({"TERM_PROGRAM": "vscode"}, True, "utf-8", True),
        ({"MSYSTEM": "MINGW64"}, True, "utf-8", True),
        # The legacy Windows console: its fonts lack the glyphs whatever the encoding.
        ({}, True, "utf-8", False),
        ({"LANG": "en_US.UTF-8", "TERM": "xterm-256color"}, False, "ascii", True),
        ({"TERM": "xterm-256color"}, False, "utf-8", True),
        ({"TERM": "xterm-256color", "LANG": "C"}, False, "ascii", False),
        ({"TERM": "dumb", "LANG": "en_US.UTF-8"}, False, "utf-8", False),
        ({"TERM": "linux", "LANG": "en_US.UTF-8"}, False, "utf-8", False),
    ],
)
def test_unicode_support_is_judged_from_the_terminal(
    env, is_windows, encoding, unicode
):
    detected = detect_terminal(
        env=env,
        is_windows=is_windows,
        stdout_encoding=encoding,
        console=Console(force_terminal=True, color_system="truecolor"),
        query_theme=lambda: None,
    )
    assert detected.unicode is unicode


@pytest.mark.parametrize("colour_system", ["truecolor", "256", "standard", None])
def test_colour_support_comes_from_rich(colour_system):
    console = Console(force_terminal=True, color_system=colour_system)
    detected = detect_terminal(
        env={}, is_windows=False, console=console, query_theme=lambda: None
    )
    assert detected.colour_system == colour_system


def test_the_theme_is_read_from_the_terminals_reply():
    # Either terminator, and components of two or four hex digits.
    assert parse_theme_reply(_THEME_REPLY) == _THEME


def test_a_theme_reply_missing_any_colour_is_no_theme():
    without_yellow = _THEME_REPLY.replace("\x1b]4;3;rgb:c1c1/9c9c/0000\x1b\\", "")
    assert parse_theme_reply(without_yellow) is None
    # A terminal that answers only the device attributes query.
    assert parse_theme_reply("\x1b[?1;2c") is None


@pytest.mark.parametrize(
    ("colour_system", "asked"),
    [("truecolor", True), ("256", True), ("standard", False), (None, False)],
)
def test_the_theme_is_asked_for_only_with_256_colours_or_more(colour_system, asked):
    console = Console(force_terminal=True, color_system=colour_system)
    queries: list[None] = []

    def query_theme() -> TerminalTheme:
        queries.append(None)
        return _THEME

    detected = detect_terminal(
        env={}, is_windows=False, console=console, query_theme=query_theme
    )
    assert bool(queries) is asked
    assert detected.theme == (_THEME if asked else None)


@pytest.mark.parametrize(
    ("colour_system", "depth", "blended"),
    [
        ("truecolor", ColorDepth.TRUE_COLOR, True),
        ("256", ColorDepth.DEPTH_8_BIT, True),
        ("standard", ColorDepth.DEPTH_4_BIT, False),
        ("windows", ColorDepth.DEPTH_4_BIT, False),
        (None, ColorDepth.DEPTH_1_BIT, False),
    ],
)
def test_the_ui_is_drawn_at_the_detected_colour_depth(
    monkeypatch, colour_system, depth, blended
):
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.delenv("PROMPT_TOOLKIT_COLOR_DEPTH", raising=False)
    terminal = TerminalSupport(colour_system=colour_system, unicode=True, theme=_THEME)
    assert terminal.colour_depth() is depth
    assert terminal.blended_colour is blended


def test_colours_are_blended_only_with_the_terminals_theme():
    assert not TerminalSupport(colour_system="truecolor", unicode=True).blended_colour


def test_the_users_prompt_toolkit_colour_setting_wins(monkeypatch):
    monkeypatch.setenv("PROMPT_TOOLKIT_COLOR_DEPTH", "DEPTH_4_BIT")
    assert _FULL.colour_depth() is None


def test_every_symbol_has_an_ascii_stand_in():
    assert _FULL.symbols is UNICODE_SYMBOLS
    assert TerminalSupport(colour_system=None, unicode=False).symbols is ASCII_SYMBOLS
    for field in ASCII_SYMBOLS.__dataclass_fields__:
        assert getattr(ASCII_SYMBOLS, field).isascii()
        assert getattr(ASCII_SYMBOLS, field)
