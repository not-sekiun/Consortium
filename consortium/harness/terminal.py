"""What the terminal running the harness can show, and the symbols the UI draws with.

``detect_terminal`` runs once, before the UI takes over stdout, and everything the UI
draws adapts to what it finds. Colour support comes from rich, which reads NO_COLOR,
FORCE_COLOR, COLORTERM, TERM and the Windows console. Unicode support is judged from the
terminal in use as well as the output encoding: the encoding alone does not say whether
the console's font can draw the glyphs, and the legacy Windows console's cannot.

Where the terminal has 256 colours or more, its colour theme is asked for too (OSC 10,
11 and 4), so what the UI draws in shades can be blended from the theme's own colours
rather than from fixed ones.
"""

import os
import re
import sys
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass

from prompt_toolkit.output import ColorDepth
from rich.console import Console


@dataclass(frozen=True)
class Symbols:
    """The characters the UI draws with, beyond plain text."""

    rule: str  # repeated to draw the line above the prompt
    prompt: str
    spinner: str  # one frame per character
    bullet: str  # marks a reply, or the loaded model
    cross: str  # marks a failure
    separator: str
    ellipsis: str
    gutter: str  # runs down the side of a block of text


UNICODE_SYMBOLS = Symbols(
    rule="─",
    prompt="❯",
    spinner="⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏",
    bullet="●",
    cross="✗",
    separator="·",
    ellipsis="…",
    gutter="│",
)
ASCII_SYMBOLS = Symbols(
    rule="-",
    prompt=">",
    spinner="|/-\\",
    bullet="*",
    cross="x",
    separator="|",
    ellipsis="...",
    gutter="|",
)


RGB = tuple[int, int, int]


@dataclass(frozen=True)
class TerminalTheme:
    """The colours the terminal's theme declares, as it reported them."""

    foreground: RGB
    background: RGB
    blue: RGB
    bright_blue: RGB
    yellow: RGB
    bright_yellow: RGB


_RGB_COLOUR_SYSTEMS = ("truecolor", "256")


@dataclass(frozen=True)
class TerminalSupport:
    """What the terminal can show.

    ``colour_system`` is rich's name for the terminal's colours: ``"truecolor"``,
    ``"256"``, ``"standard"``, ``"windows"``, or None for no colour at all. ``theme``
    is the terminal's colour theme, when it has 256 colours or more and reported it.
    """

    colour_system: str | None
    unicode: bool
    theme: TerminalTheme | None = None

    @property
    def symbols(self) -> Symbols:
        return UNICODE_SYMBOLS if self.unicode else ASCII_SYMBOLS

    @property
    def blended_colour(self) -> bool:
        """Whether colours can be blended from the theme's own colours.

        That takes 256 colours or more, and a terminal that reported its theme.
        """
        return self.colour_system in _RGB_COLOUR_SYSTEMS and self.theme is not None

    def colour_depth(self) -> ColorDepth | None:
        """The colour depth to draw the UI at; None leaves prompt_toolkit's choice.

        prompt_toolkit assumes 256 colours on most terminals, even ones with true
        colour. Settings the user made for prompt_toolkit itself (NO_COLOR,
        PROMPT_TOOLKIT_COLOR_DEPTH) win.
        """
        if ColorDepth.from_env() is not None:
            return None
        return {
            "truecolor": ColorDepth.TRUE_COLOR,
            "256": ColorDepth.DEPTH_8_BIT,
            "standard": ColorDepth.DEPTH_4_BIT,
            "windows": ColorDepth.DEPTH_4_BIT,
        }.get(self.colour_system or "", ColorDepth.DEPTH_1_BIT)


# Terminals known to render Unicode well, by environment variable or by TERM_PROGRAM.
_MODERN_TERMINAL_VARIABLES = (
    "WT_SESSION",
    "KITTY_WINDOW_ID",
    "WEZTERM_EXECUTABLE",
    "ALACRITTY_SOCKET",
    "ALACRITTY_LOG",
    "KONSOLE_VERSION",
    "VTE_VERSION",
)
_MODERN_TERMINAL_PROGRAMS = frozenset(
    {
        "vscode",
        "iterm.app",
        "wezterm",
        "ghostty",
        "alacritty",
        "hyper",
        "tabby",
        "warpterminal",
    }
)


def _supports_unicode(env: Mapping[str, str], windows: bool, encoding: str) -> bool:
    term = env.get("TERM", "").lower()
    if term in ("dumb", "vt100", "vt220", "linux"):
        return False
    if windows:
        # The legacy console's fonts lack most symbols whatever the stream's encoding,
        # so trust only terminals that announce themselves. Any TERM at all means a
        # terminal emulator (mintty, MSYS2, Cygwin) rather than the legacy console.
        return bool(
            any(env.get(name) for name in _MODERN_TERMINAL_VARIABLES)
            or env.get("TERM_PROGRAM", "").lower() in _MODERN_TERMINAL_PROGRAMS
            or env.get("ConEmuPID")
            or env.get("ANSICON")
            or env.get("MSYSTEM")
            or term
        )
    locale = (env.get("LC_ALL") or env.get("LC_CTYPE") or env.get("LANG") or "").lower()
    return any("utf-8" in text or "utf8" in text for text in (encoding.lower(), locale))


# The theme's colours, asked for as the default foreground (OSC 10), the background
# (OSC 11) and the ANSI palette's yellow, blue and their bright forms (OSC 4). Device
# attributes (DA1) are asked for last: every terminal answers them, so their reply
# marks the end of whatever the terminal will say, and nothing is left waiting.
_THEME_SLOTS = {3: "yellow", 4: "blue", 11: "bright_yellow", 12: "bright_blue"}
_THEME_QUERY = (
    "\x1b]10;?\x1b\\\x1b]11;?\x1b\\"
    + "".join(f"\x1b]4;{slot};?\x1b\\" for slot in _THEME_SLOTS)
    + "\x1b[c"
)
_THEME_REPLY = re.compile(
    r"\x1b\](10|11|4;\d+);rgb:([0-9a-fA-F]{1,4})/([0-9a-fA-F]{1,4})/([0-9a-fA-F]{1,4})"
    r"(?:\x07|\x1b\\)"
)
_DEVICE_ATTRIBUTES_REPLY = re.compile(r"\x1b\[\?[0-9;]*c")


def _scale(component: str) -> int:
    """An OSC colour component (one to four hex digits) as 0-255."""
    return int(component, 16) * 255 // ((1 << (4 * len(component))) - 1)


def parse_theme_reply(reply: str) -> TerminalTheme | None:
    """The theme in the terminal's reply to the theme query, or None if any of it is
    missing."""
    colours: dict[str, RGB] = {}
    for kind, red, green, blue in _THEME_REPLY.findall(reply):
        rgb = (_scale(red), _scale(green), _scale(blue))
        if kind == "10":
            colours["foreground"] = rgb
        elif kind == "11":
            colours["background"] = rgb
        elif (name := _THEME_SLOTS.get(int(kind[2:]))) is not None:
            colours[name] = rgb
    try:
        return TerminalTheme(**colours)
    except TypeError:
        return None


def _read_reply_windows(timeout: float) -> str:
    import ctypes
    import msvcrt
    from ctypes import wintypes

    # A library object of its own, so declaring the signatures does not change them for
    # anything else that calls kernel32 through `ctypes.windll`. Without them, a handle
    # (pointer sized) would be truncated to a C int on 64-bit Windows.
    kernel32 = ctypes.WinDLL("kernel32")
    kernel32.GetStdHandle.argtypes = [wintypes.DWORD]
    kernel32.GetStdHandle.restype = wintypes.HANDLE
    kernel32.GetConsoleMode.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel32.GetConsoleMode.restype = wintypes.BOOL
    kernel32.SetConsoleMode.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.SetConsoleMode.restype = wintypes.BOOL

    output = kernel32.GetStdHandle(wintypes.DWORD(-11 & 0xFFFFFFFF))
    input_ = kernel32.GetStdHandle(wintypes.DWORD(-10 & 0xFFFFFFFF))
    output_mode = wintypes.DWORD()
    input_mode = wintypes.DWORD()
    if not (
        kernel32.GetConsoleMode(output, ctypes.byref(output_mode))
        and kernel32.GetConsoleMode(input_, ctypes.byref(input_mode))
    ):
        return ""
    reply = ""
    try:
        # Out, escape sequences; in, no echo or line buffering, and the reply as
        # escape sequences rather than keys. A console that refuses either (an older
        # one, without virtual terminal support) would print the query as text and
        # never answer it, so it is not asked.
        if not (
            kernel32.SetConsoleMode(output, output_mode.value | 0x0004)
            and kernel32.SetConsoleMode(input_, (input_mode.value & ~0x0006) | 0x0200)
        ):
            return ""
        sys.stdout.write(_THEME_QUERY)
        sys.stdout.flush()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if not msvcrt.kbhit():
                time.sleep(0.002)
                continue
            reply += msvcrt.getwch()
            if reply.endswith("c") and _DEVICE_ATTRIBUTES_REPLY.search(reply):
                break
    finally:
        kernel32.SetConsoleMode(input_, input_mode.value)
        kernel32.SetConsoleMode(output, output_mode.value)
    return reply


def _read_reply_posix(timeout: float) -> str:
    import select
    import termios
    import tty

    descriptor = sys.stdin.fileno()
    attributes = termios.tcgetattr(descriptor)
    reply = ""
    try:
        tty.setcbreak(descriptor)
        sys.stdout.write(_THEME_QUERY)
        sys.stdout.flush()
        deadline = time.monotonic() + timeout
        while (remaining := deadline - time.monotonic()) > 0:
            ready, _, _ = select.select([descriptor], [], [], remaining)
            if not ready:
                break
            data = os.read(descriptor, 1024).decode("latin-1")
            if not data:
                break
            reply += data
            if _DEVICE_ATTRIBUTES_REPLY.search(reply):
                break
    finally:
        termios.tcsetattr(descriptor, termios.TCSADRAIN, attributes)
    return reply


def query_terminal_theme(timeout: float = 0.25) -> TerminalTheme | None:
    """Ask the terminal for its colour theme; None if it does not say.

    The reply comes in on stdin, so call it before anything else reads input. Most
    terminals answer within milliseconds; ``timeout`` only bounds a silent one.
    """
    try:
        if not (sys.stdin.isatty() and sys.stdout.isatty()):
            return None
        if os.name == "nt":
            reply = _read_reply_windows(timeout)
        else:
            import termios

            try:
                reply = _read_reply_posix(timeout)
            # Not an OSError: a terminal that will not take the settings (a stdin
            # that is a TTY yet no controlling terminal, say) does not say its theme.
            except termios.error:
                return None
    except OSError, ValueError:
        return None
    return parse_theme_reply(reply)


def detect_terminal(
    *,
    env: Mapping[str, str] | None = None,
    is_windows: bool | None = None,
    stdout_encoding: str | None = None,
    console: Console | None = None,
    query_theme: Callable[[], TerminalTheme | None] = query_terminal_theme,
) -> TerminalSupport:
    """Detect the terminal's colour and Unicode support, and its colour theme.

    Call it before the UI takes over stdout and stdin.
    """
    environ = os.environ if env is None else env
    windows = os.name == "nt" if is_windows is None else is_windows
    if stdout_encoding is None:
        stdout_encoding = getattr(sys.stdout, "encoding", None) or ""
    colour_system = (Console() if console is None else console).color_system
    return TerminalSupport(
        colour_system=colour_system,
        unicode=_supports_unicode(environ, windows, stdout_encoding),
        theme=query_theme() if colour_system in _RGB_COLOUR_SYSTEMS else None,
    )
