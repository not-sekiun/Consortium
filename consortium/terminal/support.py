# Whether the terminal can show more than ASCII, for programs that draw with symbols.

import os
import sys

# Terminals known to render Unicode well, by environment variable or by TERM_PROGRAM.
_MODERN_TERMINAL_VARIABLES = (
    "WT_SESSION",
    "KITTY_WINDOW_ID",
    "WEZTERM_EXECUTABLE",
    "ALACRITTY_SOCKET",
    "ALACRITTY_LOG",
    "KONSOLE_VERSION",
    "VTE_VERSION",
    "ConEmuPID",
    "ANSICON",
    "MSYSTEM",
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


# Judged from the terminal as well as the encoding, which does not say whether the font can
# draw the symbols.
def supports_unicode() -> bool:
    # While Rich shows a spinner or a progress bar, a stand-in without an encoding replaces
    # the stream.
    stdout = getattr(sys.stdout, "rich_proxied_file", sys.stdout)
    if (stdout.encoding or "").lower() not in ("utf-8", "utf8"):
        return False
    term = os.environ.get("TERM", "").lower()
    if term in ("dumb", "unknown", "vt100", "vt220", "linux"):
        return False
    if sys.platform != "win32":
        return True
    # The fonts of the legacy console lack most symbols, so trust only terminals that
    # announce themselves. Any TERM at all means a terminal emulator (mintty, MSYS2,
    # Cygwin) and not the legacy console.
    return bool(
        term
        or any(os.environ.get(name) for name in _MODERN_TERMINAL_VARIABLES)
        or os.environ.get("TERM_PROGRAM", "").lower() in _MODERN_TERMINAL_PROGRAMS
    )
