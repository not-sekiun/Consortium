import random

import pytest

from consortium.api.models.server_models import ReleaseModel
from consortium.harness import banner
from consortium.harness.banner import (
    ART_HEIGHT,
    ART_WIDTH,
    MIN_STARS,
    Sky,
    details_lines,
)
from consortium.harness.terminal import ASCII_SYMBOLS, TerminalSupport, TerminalTheme

# Windows Terminal's Campbell, and One Half Light.
_DARK = TerminalTheme(
    foreground=(204, 204, 204),
    background=(12, 12, 12),
    blue=(0, 55, 218),
    bright_blue=(59, 120, 255),
    yellow=(193, 156, 0),
    bright_yellow=(249, 241, 165),
)
_LIGHT = TerminalTheme(
    foreground=(56, 58, 66),
    background=(250, 250, 250),
    blue=(1, 132, 188),
    bright_blue=(97, 175, 239),
    yellow=(193, 131, 1),
    bright_yellow=(229, 192, 123),
)
_FULL = TerminalSupport(colour_system="truecolor", unicode=True, theme=_DARK)
_BARE = TerminalSupport(colour_system=None, unicode=False)
_ANSI_STYLES = {style for styles in banner._ANSI_STYLES.values() for style in styles}
_SHOOTING_STAR = {"✦", "╱"}


def _text(fragments) -> str:
    return "".join(text for _, text in fragments)


_LETTERING = _text(
    Sky(random.Random(0), _FULL, density=0, min_stars=0).art_frame(0)
).splitlines()
_TEXT_CELLS = {
    (row, column)
    for row, line in enumerate(_LETTERING)
    for column, character in enumerate(line)
    if character != " "
}


def _frames(sky: Sky, seconds: float, fps: int = 30):
    """Every frame from 0 to ``seconds``, as the UI would draw them."""
    for frame in range(int(seconds * fps) + 1):
        yield sky.art_frame(frame / fps)


def test_without_stars_the_art_is_only_the_lettering():
    assert "\\____/\\____/" in _LETTERING[8]
    assert _LETTERING[-1].endswith("[Ad astra!]")
    assert {c for line in _LETTERING[:4] for c in line} == {" "}
    assert len(_LETTERING) == ART_HEIGHT


def test_the_sky_ends_with_the_art_behind_unchanged_lettering():
    sky = Sky(random.Random(0), _FULL)
    for fragments in _frames(sky, 1):
        lines = _text(fragments).splitlines()
        # No wider than the art, whose widest line ends with "[Ad astra!]".
        assert [len(line) for line in lines] == [ART_WIDTH] * ART_HEIGHT
        for row, column in _TEXT_CELLS:
            assert lines[row][column] == _LETTERING[row][column]


_TEXT_ROWS = {row for row, _ in _TEXT_CELLS}


def test_stars_are_dense_and_keep_clear_of_the_lettering():
    sky = Sky(random.Random(0), _FULL)
    lit = sky.cells(0)
    assert len(lit) >= MIN_STARS
    for row, column in lit:
        # On the lettering's rows a star keeps a cell clear all round; the rows
        # between hold no lettering, so a star there can sit right above or below it.
        if row in _TEXT_ROWS:
            assert all(
                (row + dr, column + dc) not in _TEXT_CELLS
                for dr in (-1, 0, 1)
                for dc in (-1, 0, 1)
            )
        else:
            assert (row, column) not in _TEXT_CELLS


def test_the_rows_just_above_and_below_the_lettering_are_open_sky():
    lettering_rows = sorted(row for row in _TEXT_ROWS if "_" in _LETTERING[row])
    above, below = lettering_rows[0] - 1, lettering_rows[-1] + 1
    sky = Sky(random.Random(0), _FULL)
    lit = sky.cells(0)
    for row in (above, below):
        assert row not in _TEXT_ROWS
        assert sum(1 for r, _ in lit if r == row) >= 5


@pytest.mark.parametrize(
    ("density", "min_stars", "stars"),
    [(0.5, 0, round(len(banner._FREE_CELLS) * 0.5)), (0.01, 200, 200), (0, 0, 0)],
)
def test_the_star_count_is_a_share_of_the_free_sky_with_a_floor(
    density, min_stars, stars
):
    sky = Sky(random.Random(0), _FULL, density=density, min_stars=min_stars)
    # In colour every star shows; with no shooting star yet, only stars and glints.
    lit = sky.cells(0)
    assert len([cell for cell in lit if cell in sky._star_cells]) == stars


def test_stars_twinkle_where_they_are():
    # The first shooting star comes no sooner than 2.5 seconds in.
    sky = Sky(random.Random(0), _FULL)
    frames = [sky.cells(frame / 30) for frame in range(60)]
    # In colour every star shows in every frame, so the cells lit throughout are the
    # stars. The only others are glints beside a bright star at the peak of a twinkle.
    stars = set.intersection(*(set(frame) for frame in frames))
    for frame in frames:
        for row, column in frame.keys() - stars:
            assert (row, column - 1) in stars or (row, column + 1) in stars
    assert any(frame != frames[0] for frame in frames)


def test_now_and_then_a_shooting_star_passes_behind_the_lettering():
    sky = Sky(random.Random(0), _FULL)
    seen = False
    for fragments in _frames(sky, 20):
        lines = _text(fragments).splitlines()
        seen = seen or any(c in _SHOOTING_STAR for line in lines for c in line)
        for row, column in _TEXT_CELLS:
            assert lines[row][column] == _LETTERING[row][column]
    assert seen


def test_stars_are_coloured_but_never_paint_a_background():
    sky = Sky(random.Random(0), _FULL)
    styles = {style for fragments in _frames(sky, 5) for style, _ in fragments}
    assert any(style.startswith("fg:#") for style in styles)
    assert not any("bg:" in style for style in styles)


def _rgb(style: str) -> tuple[int, int, int]:
    assert style.startswith("fg:#")
    return int(style[4:6], 16), int(style[6:8], 16), int(style[8:10], 16)


def _distance(first, second) -> int:
    return sum(abs(a - b) for a, b in zip(first, second, strict=True))


@pytest.mark.parametrize("theme", [_DARK, _LIGHT])
def test_stars_brighten_from_the_themes_background_to_its_colours(theme):
    shading = banner._Shading(
        TerminalSupport(colour_system="truecolor", unicode=True, theme=theme)
    )
    for tint, _ in banner._STAR_TINTS:
        shades = [_rgb(shading.style(tint, step / 10)) for step in range(11)]
        assert shades[0] == theme.background
        # Each step stands further out from the background, light or dark.
        distances = [_distance(shade, theme.background) for shade in shades]
        assert distances == sorted(distances)
        assert distances[0] < distances[-1]
    # The theme's white is its foreground, which reads on either background.
    assert _rgb(shading.style(banner._Tint("white", 0.0), 1.0)) == theme.foreground


def test_a_hue_shows_in_whichever_form_stands_out_from_the_background():
    def full(theme):
        terminal = TerminalSupport(colour_system="truecolor", unicode=True, theme=theme)
        return _rgb(banner._Shading(terminal).style(banner._Tint("blue", 1.0), 1.0))

    assert full(_DARK) == _DARK.bright_blue
    assert full(_LIGHT) == _LIGHT.blue


def _shades(terminal: TerminalSupport) -> set[str]:
    shading = banner._Shading(terminal)
    return {
        shading.style(banner._Tint("yellow", 1.0), step / 100) for step in range(101)
    }


def test_with_256_colours_the_shades_come_in_fewer_steps():
    true_colour = _shades(_FULL)
    palette = _shades(TerminalSupport(colour_system="256", unicode=True, theme=_DARK))
    assert len(palette) == banner.BRIGHTNESS_STEPS_256
    assert len(true_colour) > 4 * len(palette)


@pytest.mark.parametrize(
    "terminal",
    [
        TerminalSupport(colour_system="standard", unicode=True),
        TerminalSupport(colour_system="windows", unicode=True),
        # A terminal that did not report its theme gets the theme's named colours.
        TerminalSupport(colour_system="truecolor", unicode=True),
    ],
)
def test_with_16_colours_stars_are_dim_normal_or_bright(terminal):
    assert _shades(terminal) == set(banner._ANSI_STYLES["yellow"])
    sky = Sky(random.Random(0), terminal)
    for fragments in _frames(sky, 20):
        for style, _ in fragments:
            assert style.startswith("class:art.") or style in _ANSI_STYLES


def test_without_colour_or_unicode_the_stars_are_plain_ascii():
    sky = Sky(random.Random(0), _BARE)
    for fragments in _frames(sky, 20):
        for style, text in fragments:
            assert text.isascii()
            assert not style.startswith("fg:")
            if not style.startswith("class:art."):
                assert style == ""


def test_without_colour_the_twinkle_shows_in_the_characters():
    sky = Sky(random.Random(0), TerminalSupport(colour_system=None, unicode=True))
    shown = [_text(sky.art_frame(frame / 30)) for frame in range(30)]
    assert len(set(shown)) > 1


def test_while_loading_the_server_details_show_as_pending():
    release = ReleaseModel(version="1.0.0", codename="Test", datetime_released=None)
    text = _text(details_lines(None, release, loading=True))

    assert "Harness Release    : v1.0.0 (Test)" in text
    assert "Connection Status  : Connecting…" in text
    assert "Server Release     : …" in text


def test_without_unicode_the_pending_details_are_ascii():
    text = _text(details_lines(None, None, loading=True, symbols=ASCII_SYMBOLS))

    assert text.isascii()
    assert "Connection Status  : Connecting..." in text


def test_the_sky_runs_four_columns_either_side_of_the_lettering():
    lettering = [line for line in _LETTERING if "_" in line]
    assert min(len(line) - len(line.lstrip()) for line in lettering) == 4
    assert max(len(line.rstrip()) for line in lettering) == ART_WIDTH - 4
    # "[Ad astra!]" is right-aligned to the sky's edge.
    assert _LETTERING[-1].rstrip().endswith("[Ad astra!]")
    assert len(_LETTERING[-1].rstrip()) == ART_WIDTH
