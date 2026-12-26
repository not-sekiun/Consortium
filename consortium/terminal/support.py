# Whether to print with color and with more than ASCII, for the programs that show text. The
# server imports this module, so it uses only the standard library.

import os
import sys
from typing import Literal

# The values of the settings in the `terminal` section of each configuration file.
ColorSetting = Literal["auto", "always", "never"]
SymbolsSetting = Literal["auto", "unicode", "ascii"]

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


# `auto` follows https://no-color.org, FORCE_COLOR, and whether anyone is there to see it.
def use_color(setting: ColorSetting) -> bool:
    if setting != "auto":
        return setting == "always"
    if os.environ.get("NO_COLOR"):
        return False
    if os.environ.get("FORCE_COLOR"):
        return True
    return sys.stdout.isatty() and os.environ.get("TERM", "").lower() not in (
        "dumb",
        "unknown",
    )


# Tells what decides by itself, such as prompt_toolkit and argparse, and the programs that
# this one starts.
def export_color(color: bool) -> None:
    if color:
        os.environ.pop("NO_COLOR", None)
    else:
        os.environ["NO_COLOR"] = "1"


# `auto` judges from the terminal as well as the encoding, which does not say whether the
# font can draw the symbols. No setting gets symbols through an encoding that lacks them.
def use_unicode(setting: SymbolsSetting) -> bool:
    if setting == "ascii":
        return False
    # While Rich shows a spinner or a progress bar, a stand-in without an encoding replaces
    # the stream.
    stdout = getattr(sys.stdout, "rich_proxied_file", sys.stdout)
    if (stdout.encoding or "").lower() not in ("utf-8", "utf8"):
        return False
    if setting == "unicode":
        return True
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
