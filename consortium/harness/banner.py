"""The harness's startup banner: the Consortium "ad astra" lettering over a twinkling
starfield, and the session details.

The lettering matches the REPL client's banner
(``consortium/client/utils/banner_command_utils.py``); the harness keeps its own copy
because it may not import ``consortium.client``.

Behind the lettering, and no wider than it, sits a still sky of dense stars, crossed
now and then by a shooting star. The stars stay where they are and twinkle in place: each one's brightness follows
two layered sine waves at its own frequencies, so it shimmers smoothly instead of
stepping through frames. Stars keep a cell clear of the lettering so it stays legible;
shooting stars pass behind it.

The stars take their colours from the terminal's own theme: its white (the default
foreground), blue and yellow. How finely their brightness can vary depends on the
terminal's support (see ``consortium.harness.terminal``):

- true colour: each star blends smoothly from the theme's background to its colour;
- 256 colours: the same blend, in a few steps, each snapped to the palette;
- 16 colours, or a terminal that did not report its theme: the theme's named colours,
  dim, normal or bright;
- no colour: the choice of character alone.

Blending from the theme's background makes a faint star fade into whatever the
background is, so the sky reads on light themes as on dark ones. Where Unicode may not
render the stars are plain ASCII. The stars never paint a background colour. The UI
redraws the art with ``Sky.art_frame(seconds)``.
"""

import asyncio
import math
import random
import re
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple

from prompt_toolkit.formatted_text import StyleAndTextTuples
from prompt_toolkit.styles import Style

from consortium.api.models.enums import State
from consortium.api.models.server_models import ReleaseModel
from consortium.api.rest import RestAPI
from consortium.harness.config import ServerConfig
from consortium.harness.terminal import (
    RGB,
    UNICODE_SYMBOLS,
    Symbols,
    TerminalSupport,
    TerminalTheme,
)

RELEASE_JSON_FILE = Path(__file__).parents[2] / "data" / "release.json"

# The lettering, set four columns in from the left. The sky (added by Sky) runs four
# columns past it on the right, and "[Ad astra!]" sits right-aligned under it.
_SKY_MARGIN = 4
_LETTERING = (
    "       __________  _   _______ ____  ____  ____________  ____  ___",
    "      / ____/ __ \\/ | / / ___// __ \\/ __ \\/_  __/  _/ / / /  |/  /",
    "     / /   / / / /  |/ /\\__ \\/ / / / /_/ / / /  / // / / / /|_/ /",
    "    / /___/ /_/ / /|  /___/ / /_/ / _, _/ / / _/ // /_/ / /  / /",
    "    \\____/\\____/_/ |_//____/\\____/_/ |_| /_/ /___/\\____/_/  /_/",
)
_TAGLINE = "[Ad astra!]"
_ART_COLUMNS = max(len(line) for line in _LETTERING) + _SKY_MARGIN
_AD_ASTRA = (
    "\n" * 4
    + "".join(f"[red]{line}\n" for line in _LETTERING)
    + "\n" * 3
    + " " * (_ART_COLUMNS - len(_TAGLINE))
    + f"[cyan]{_TAGLINE}"
)

STYLE = Style.from_dict(
    {
        "art.red": "bold ansired",
        "art.white": "bold ansiwhite",
        "art.cyan": "bold ansicyan",
        "label": "bold",
        "value": "bold ansicyan",
        "good": "bold ansigreen",
        "bad": "bold ansired",
        "pending": "#d7af00",
        "noun": "bold ansimagenta",
        "role.admin": "bold ansired",
        "role.operator": "bold ansigreen",
        "role.spectator": "bold ansicyan",
    }
)


def _parse_art(markup: str) -> list[list[tuple[str, str]]]:
    """Split the art into lines of (colour, character) cells, padded to one width."""
    lines: list[list[tuple[str, str]]] = [[]]
    colour = "white"
    for index, part in enumerate(re.split(r"\[(red|white|cyan)\]", markup)):
        if index % 2:
            colour = part
            continue
        for character in part:
            if character == "\n":
                lines.append([])
                colour = "white"
            else:
                lines[-1].append((colour, character))
    width = max(len(line) for line in lines)
    return [line + [("white", " ")] * (width - len(line)) for line in lines]


_ART = _parse_art(_AD_ASTRA)
ART_WIDTH = len(_ART[0])
ART_HEIGHT = len(_ART)

_TEXT_ROWS = frozenset(
    row for row, line in enumerate(_ART) if any(c != " " for _, c in line)
)
# The cells stars stay off so the lettering reads cleanly: the lettering itself, the
# cells either side of it, and, among the lettering's own rows, those above and below
# it too, so no star sits inside a letter. The rows just above and below the lettering
# hold none of it and stay open sky. Shooting stars only stay off the lettering.
_NEAR_TEXT = frozenset(
    (row + dr, column + dc)
    for row, line in enumerate(_ART)
    for column, (_, character) in enumerate(line)
    if character != " "
    for dr in (-1, 0, 1)
    if row + dr in _TEXT_ROWS
    for dc in (-1, 0, 1)
)


# The cells a star may sit on. The sky is exactly as wide as the art, ending with
# "[Ad astra!]", so it is the same small area on every terminal.
_FREE_CELLS = tuple(
    (row, column)
    for row in range(ART_HEIGHT)
    for column in range(ART_WIDTH)
    if (row, column) not in _NEAR_TEXT
)


def _is_text(row: int, column: int) -> bool:
    return _ART[row][column][1] != " "


# --- The sky -------------------------------------------------------------------------

# The share of the sky's free cells (those clear of the lettering) that hold a star,
# and the fewest stars there are whatever the density.
STAR_DENSITY = 0.16
MIN_STARS = 90
TWINKLE_AMPLITUDE = 0.48  # How far a star's brightness swings as it twinkles.
# The animation's frame rate. prompt_toolkit asks for the art several times per redraw
# (to measure as well as to draw it), so each frame is worked out once and kept.
FRAMES_PER_SECOND = 15


class _Tint(NamedTuple):
    """A star's colour: the theme's white, with ``mix`` of its blue or yellow."""

    hue: str  # "white", "blue" or "yellow"
    mix: float  # 0 is the theme's white, 1 the hue itself


# Star tints, as stellar classes run, with how often each is picked.
_STAR_TINTS: tuple[tuple[_Tint, float], ...] = (
    (_Tint("white", 0.0), 0.36),
    (_Tint("blue", 0.5), 0.26),  # blue-white
    (_Tint("blue", 1.0), 0.11),  # sapphire
    (_Tint("yellow", 0.3), 0.14),  # ivory
    (_Tint("yellow", 1.0), 0.13),  # gold
)
_SHOOTING_STAR_HEAD = _Tint("white", 0.0)
_SHOOTING_STAR_TAIL = _Tint("blue", 0.5)

# With 256 colours, the steps a star's brightness is drawn in between the background
# and its full colour. Each is snapped to the palette, so more would only blur.
BRIGHTNESS_STEPS_256 = 6
# With 16 colours, the brightness below which a star is dim, and at or above which it
# is bright; between them it is drawn normally.
DIM_BELOW = 0.42
BRIGHT_FROM = 0.74
# The styles for each, by hue. A tint draws in its hue when that makes up half of it
# or more, and in the theme's white, the default foreground, otherwise.
_ANSI_STYLES = {
    "white": ("dim", "", "bold"),
    "blue": ("dim ansiblue", "ansiblue", "bold ansibrightblue"),
    "yellow": ("dim ansiyellow", "ansiyellow", "bold ansibrightyellow"),
}


def _mix(start: RGB, end: RGB, amount: float) -> RGB:
    return (
        round(start[0] + (end[0] - start[0]) * amount),
        round(start[1] + (end[1] - start[1]) * amount),
        round(start[2] + (end[2] - start[2]) * amount),
    )


def _luminance(rgb: RGB) -> float:
    def linear(component: int) -> float:
        value = component / 255
        return value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4

    red, green, blue = (linear(component) for component in rgb)
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def _contrast(first: RGB, second: RGB) -> float:
    lighter, darker = sorted((_luminance(first), _luminance(second)), reverse=True)
    return (lighter + 0.05) / (darker + 0.05)


class _Shading:
    """The prompt_toolkit style a tint takes at a brightness, as finely as the
    terminal can show it. Brightness runs from 0 (unseen) to 1 (full colour)."""

    def __init__(self, terminal: TerminalSupport) -> None:
        self._coloured = terminal.colour_system is not None
        self._theme = terminal.theme if terminal.blended_colour else None
        self._steps = (
            None if terminal.colour_system == "truecolor" else BRIGHTNESS_STEPS_256
        )
        self._full: dict[_Tint, RGB] = {}

    def _full_colour(self, theme: TerminalTheme, tint: _Tint) -> RGB:
        if tint not in self._full:
            # Of the hue's normal and bright forms, the one that stands out more from
            # the background: the bright form on most dark themes, the normal on light.
            normal, bright = {
                "white": (theme.foreground, theme.foreground),
                "blue": (theme.blue, theme.bright_blue),
                "yellow": (theme.yellow, theme.bright_yellow),
            }[tint.hue]
            hue = max(
                (normal, bright),
                key=lambda colour: _contrast(colour, theme.background),
            )
            self._full[tint] = _mix(theme.foreground, hue, tint.mix)
        return self._full[tint]

    def style(self, tint: _Tint, brightness: float) -> str:
        brightness = min(max(brightness, 0.0), 1.0)
        if self._theme is not None:
            if self._steps is not None:
                # The faintest step still shows: never all the way to the background.
                brightness = max(1, round(brightness * self._steps)) / self._steps
            red, green, blue = _mix(
                self._theme.background, self._full_colour(self._theme, tint), brightness
            )
            return f"fg:#{red:02x}{green:02x}{blue:02x}"
        if self._coloured:
            styles = _ANSI_STYLES[tint.hue if tint.mix >= 0.5 else "white"]
            if brightness < DIM_BELOW:
                return styles[0]
            return styles[1] if brightness < BRIGHT_FROM else styles[2]
        return ""


# Glyphs for each brightness tier (dim, mid, bright), faintest first, keyed by
# (colour, Unicode). Without colour only the character shows the twinkle, so a dim
# star's faintest frame is a blank.
_GLYPHS: dict[tuple[bool, bool], tuple[tuple[str, ...], ...]] = {
    (True, True): (
        (".", "·", "·", "•"),
        (".", "·", "•", "*", "+"),
        ("·", "•", "+", "*", "✦"),
    ),
    (True, False): (
        (".", ".", ".", ","),
        (".", ".", ":", "+", "*"),
        (".", ":", "+", "*", "#"),
    ),
    (False, True): (
        (" ", ".", "·", "·"),
        (".", "·", "•", "+", "*"),
        ("·", "•", "+", "*", "✦"),
    ),
    (False, False): (
        (" ", ".", ".", ","),
        (".", ",", ":", "+", "*"),
        (".", ":", "+", "*", "#"),
    ),
}

Cell = tuple[str, str]  # (glyph, prompt_toolkit style)


@dataclass(frozen=True, slots=True)
class _Star:
    row: int
    column: int
    tier: int  # 0 dim, 1 mid, 2 bright
    base_brightness: float
    tint: _Tint
    # Two sine waves at unrelated frequencies make the twinkle irregular.
    frequency1: float
    frequency2: float
    phase1: float
    phase2: float
    twinkle_weight: float


@dataclass(slots=True)
class _ShootingStar:
    active: bool = False
    x: float = 0.0
    y: float = 0.0
    vx: float = 0.0
    vy: float = 0.0
    tail: int = 6
    age: float = 0.0
    lifetime: float = 0.8


class Sky:
    """A still starfield behind the lettering, with the odd shooting star.

    The stars sit on distinct cells clear of the lettering and stay there. Their
    twinkle depends only on the time, so redraws for keystrokes do not speed it up;
    shooting stars move by the time passed since the last frame.
    """

    def __init__(
        self,
        rng: random.Random,
        terminal: TerminalSupport,
        density: float = STAR_DENSITY,
        min_stars: int = MIN_STARS,
    ) -> None:
        self._rng = rng
        self._terminal = terminal
        self._coloured = terminal.colour_system is not None
        self._glyphs = _GLYPHS[self._coloured, terminal.unicode]
        self._shading = _Shading(terminal)
        self._meteors = [_ShootingStar(), _ShootingStar()]
        self._next_meteor_in = rng.uniform(2.5, 6.0)
        self._seconds: float | None = None
        self._frame: tuple[int, StyleAndTextTuples] | None = None

        count = max(min_stars, round(len(_FREE_CELLS) * density))
        cells = rng.sample(_FREE_CELLS, min(count, len(_FREE_CELLS)))
        tints = [tint for tint, _ in _STAR_TINTS]
        weights = [weight for _, weight in _STAR_TINTS]
        self._stars: list[_Star] = []
        for row, column in cells:
            # Most stars are far and faint; a few are near and bright.
            depth = 0.15 + 0.85 * rng.random() ** 1.45
            frequency1 = rng.uniform(1.2, 3.8)
            self._stars.append(
                _Star(
                    row=row,
                    column=column,
                    tier=2 if depth > 0.84 else 1 if depth > 0.48 else 0,
                    base_brightness=0.22 + 0.76 * depth,
                    tint=rng.choices(tints, weights=weights)[0],
                    frequency1=frequency1,
                    frequency2=frequency1 * rng.uniform(1.61, 2.43),
                    phase1=rng.uniform(0.0, math.tau),
                    phase2=rng.uniform(0.0, math.tau),
                    twinkle_weight=rng.uniform(0.65, 1.15),
                )
            )
        self._star_cells = frozenset(cells)

    def _glyph(self, tier: int, brightness: float, wave: float) -> str:
        table = self._glyphs[tier]
        swing = wave * 0.5 + 0.5
        if self._coloured:
            score = brightness * 0.72 + swing * 0.28
        else:
            # The character is all there is, so the wave counts for more.
            score = brightness * 0.5 + swing * 0.5
        return table[int(min(max(score, 0.0), 0.999) * len(table))]

    def cells(self, seconds: float) -> dict[tuple[int, int], Cell]:
        """The sky at ``seconds``: what each lit cell shows, keyed by (row, column)."""
        step = (
            0.0
            if self._seconds is None
            else min(max(seconds - self._seconds, 0.0), 0.1)
        )
        self._seconds = seconds

        lit: dict[tuple[int, int], Cell] = {}
        for star in self._stars:
            row, column = star.row, star.column
            wave = 0.65 * math.sin(
                seconds * star.frequency1 + star.phase1
            ) + 0.35 * math.sin(seconds * star.frequency2 + star.phase2)
            brightness = min(
                max(
                    star.base_brightness
                    * (1.0 + wave * TWINKLE_AMPLITUDE * star.twinkle_weight),
                    0.10,
                ),
                1.0,
            )
            lit[row, column] = (
                self._glyph(star.tier, brightness, wave),
                self._shading.style(star.tint, brightness),
            )
            # The brightest stars glint either side at the peak of their twinkle.
            if star.tier == 2 and wave > 0.55 and brightness > 0.82:
                glint = (
                    "·" if self._terminal.unicode else ".",
                    self._shading.style(star.tint, brightness * 0.34),
                )
                for side in ((row, column - 1), (row, column + 1)):
                    # Only into a free cell that holds no star of its own, lit or not.
                    if (
                        0 <= side[1] < ART_WIDTH
                        and side not in _NEAR_TEXT
                        and side not in self._star_cells
                    ):
                        lit.setdefault(side, glint)

        self._shooting_stars(step, lit)
        return lit

    def _shooting_stars(self, step: float, lit: dict[tuple[int, int], Cell]) -> None:
        if step > 0:
            self._next_meteor_in -= step
            if self._next_meteor_in <= 0:
                for meteor in self._meteors:
                    if not meteor.active:
                        meteor.active = True
                        meteor.x = self._rng.uniform(ART_WIDTH * 0.2, ART_WIDTH * 0.95)
                        meteor.y = self._rng.uniform(0.0, ART_HEIGHT * 0.35)
                        meteor.vx = -self._rng.uniform(36.0, 60.0)
                        meteor.vy = self._rng.uniform(7.0, 14.0)
                        meteor.tail = self._rng.randint(5, 9)
                        meteor.age = 0.0
                        meteor.lifetime = self._rng.uniform(0.45, 0.85)
                        break
                self._next_meteor_in = self._rng.uniform(3.5, 8.5)

        unicode = self._terminal.unicode
        for meteor in self._meteors:
            if not meteor.active:
                continue
            meteor.age += step
            if meteor.age >= meteor.lifetime:
                meteor.active = False
                continue
            meteor.x += meteor.vx * step
            meteor.y += meteor.vy * step
            # It brightens in, then fades out.
            envelope = math.sin(math.pi * meteor.age / meteor.lifetime)
            speed = math.hypot(meteor.vx, meteor.vy) or 1.0
            ux, uy = meteor.vx / speed, meteor.vy / speed
            for segment in range(meteor.tail, -1, -1):
                column = int(round(meteor.x - ux * segment * 1.15))
                row = int(round(meteor.y - uy * segment * 0.55))
                if not (0 <= row < ART_HEIGHT and 0 <= column < ART_WIDTH):
                    continue
                # It passes behind the lettering.
                if _is_text(row, column):
                    continue
                falloff = (1.0 - segment / (meteor.tail + 1)) * envelope
                if segment == 0:
                    glyph = "✦" if unicode else "*"
                    style = self._shading.style(_SHOOTING_STAR_HEAD, falloff * 1.1)
                else:
                    if segment < 3:
                        glyph = "╱" if unicode else "/"
                    else:
                        glyph = "·" if unicode else "."
                    style = self._shading.style(_SHOOTING_STAR_TAIL, falloff * 0.85)
                lit[row, column] = (glyph, style)

    def art_frame(self, seconds: float) -> StyleAndTextTuples:
        """The lettering over the sky at ``seconds``."""
        frame = int(seconds * FRAMES_PER_SECOND)
        if self._frame is None or self._frame[0] != frame:
            self._frame = (frame, self._draw(frame / FRAMES_PER_SECOND))
        return list(self._frame[1])

    def _draw(self, seconds: float) -> StyleAndTextTuples:
        lit = self.cells(seconds)
        fragments: StyleAndTextTuples = []

        def add(style: str, text: str) -> None:
            if fragments and fragments[-1][0] == style:
                fragments[-1] = (style, fragments[-1][1] + text)
            else:
                fragments.append((style, text))

        for row in range(ART_HEIGHT):
            for column in range(ART_WIDTH):
                if _is_text(row, column):
                    colour, character = _ART[row][column]
                    add(f"class:art.{colour}", character)
                elif (row, column) in lit:
                    glyph, style = lit[row, column]
                    add(style, glyph)
                elif fragments and not fragments[-1][0].startswith("class:"):
                    # A blank shows the same in any star's style, as none paints a
                    # background, so it joins the star before it. That halves
                    # the fragments prompt_toolkit lays out, several times a redraw.
                    add(fragments[-1][0], " ")
                else:
                    add("", " ")
            add("", "\n")
        return fragments


@dataclass(frozen=True)
class ServerDetails:
    release: ReleaseModel
    username: str
    role: str
    running_listeners: int
    agents: int


async def fetch_server_details(
    server: ServerConfig | None, timeout: float = 10
) -> ServerDetails | None:
    """Log in and read what the banner shows. None when there is no server to read."""
    if server is None:
        return None
    rest_api = RestAPI(
        username=server.username,
        password=server.password,
        remote_host=server.remote_host,
        remote_port=server.remote_port,
    )
    try:
        async with asyncio.timeout(timeout):
            try:
                await rest_api.connect()
                release = await rest_api.get_server_release()
                listeners = await rest_api.get_all_listeners()
                user = await rest_api.get_own_user_info()
                agents = await rest_api.get_all_agents()
            finally:
                await rest_api.disconnect()
    except Exception:  # noqa: BLE001 - the banner only reports whether it is connected
        return None
    return ServerDetails(
        release=release,
        username=server.username,
        role=user.role.name,
        running_listeners=sum(
            listener.status.state == State.RUNNING for listener in listeners
        ),
        agents=len(agents),
    )


def load_release(path: Path = RELEASE_JSON_FILE) -> ReleaseModel | None:
    try:
        return ReleaseModel.model_validate_json(path.read_text(encoding="utf-8"))
    except OSError, ValueError:
        return None


def details_lines(
    details: ServerDetails | None,
    harness_release: ReleaseModel | None,
    *,
    loading: bool = False,
    symbols: Symbols = UNICODE_SYMBOLS,
) -> StyleAndTextTuples:
    """The lines under the art, as the REPL client prints them.

    With ``loading``, the server's values are not known yet and show as pending.
    """

    def release(model: ReleaseModel | None) -> StyleAndTextTuples:
        if model is None:
            return [("class:label", "N/A")]
        return [
            ("class:value", f"v{model.version} "),
            ("class:label", f"({model.codename})"),
        ]

    def line(label: str, value: StyleAndTextTuples) -> StyleAndTextTuples:
        return [("class:label", f"    {label:<19}: "), *value, ("", "\n")]

    server_release: StyleAndTextTuples
    connection: StyleAndTextTuples
    if loading:
        server_release = [("class:pending", symbols.ellipsis)]
        connection = [("class:pending", f"Connecting{symbols.ellipsis}")]
        listeners = agents = symbols.ellipsis
    elif details is None:
        server_release = [("class:label", "N/A")]
        connection = [("class:bad", "Disconnected")]
        listeners = agents = "N/A"
    else:
        server_release = release(details.release)
        connection = [
            ("class:good", "Connected"),
            ("class:label", f" as '{details.username}' ("),
            (f"class:role.{details.role.lower()}", details.role),
            ("class:label", ")"),
        ]
        listeners = str(details.running_listeners)
        agents = str(details.agents)

    return [
        *line(
            "Author",
            [("class:label", "Sekiun (https://github.com/not-sekiun)")],
        ),
        *line("Harness Release", release(harness_release)),
        *line("Server Release", server_release),
        *line("Connection Status", connection),
        *line(
            "Server Information",
            [
                ("class:value", listeners),
                ("class:label", " active "),
                ("class:noun", "listener"),
                ("class:label", "(s) | "),
                ("class:value", agents),
                ("class:label", " online "),
                ("class:noun", "agent"),
                ("class:label", "(s)"),
            ],
        ),
    ]
