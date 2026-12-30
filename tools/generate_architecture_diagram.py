#!/usr/bin/env python
# /// script
# requires-python = ">=3.14"
# dependencies = ["fonttools", "uharfbuzz"]
# ///
"""Generate the architecture diagram of the docs: ``docs/assets/architecture_light.svg``
and ``docs/assets/architecture_dark.svg``.

Never edit those two by hand. Change ``CLIENTS``, ``CORE``, ``EXTENSIONS`` or
``draw_architecture`` below and run this again. Text is converted to outlines, because an
SVG shown through an ``<img>`` element cannot load a web font.

The variable fonts come from https://github.com/google/fonts (both under the OFL). Save
``ofl/inter/Inter[opsz,wght].ttf`` as ``Inter.ttf`` and
``ofl/jetbrainsmono/JetBrainsMono[wght].ttf`` as ``JetBrainsMono.ttf`` in one folder, then
run from the repository root:

    uv run tools/generate_architecture_diagram.py path/to/fonts
"""

from __future__ import annotations

import argparse
import re
from dataclasses import dataclass
from pathlib import Path

import uharfbuzz as hb
from fontTools.pens.svgPathPen import SVGPathPen

ASSETS_DIRECTORY = Path(__file__).resolve().parent.parent / "docs" / "assets"

RED = "#cc241d"

# The mark sits on a 12 by 16 grid around the point (8, 8). Its squares reach 1, 2, 4 and
# 8 units from that point, and every band is 1 unit thick. D is half the diagonal of a
# 1 unit square, which is how far a 45 degree band spreads along each axis.
D = 0.7071
MARK_WALLS = (
    f"M0 {D}L4 {4 + D}V{12 - D}L0 {16 - D}Z"
    f"M{D} 0H12V{4 - D}L{12 - D} 4H{4 + D}Z"
    f"M{D} 16H12V{12 + D}L{12 - D} 12H{4 + D}Z"
)
MARK_FRAME = (
    f"M4 {4 + D}L{4 + D} 4L{6 + D} 6H{10 - D}L{12 - D} 4L12 {4 + D}L10 {6 + D}"
    f"V{10 - D}L12 {12 - D}L{12 - D} 12L{10 - D} 10H{6 + D}L{4 + D} 12"
    f"L4 {12 - D}L6 {10 - D}V{6 + D}Z"
    "M7 7V9H9V7Z"
)
MARK = MARK_WALLS + MARK_FRAME


@dataclass(frozen=True)
class Theme:
    name: str
    panel: str
    panel_border: str
    card: str
    card_border: str
    text: str
    muted: str
    line: str


LIGHT = Theme(
    name="light",
    panel="#f6f6f7",
    panel_border="#dcdce0",
    card="#ffffff",
    card_border="#d4d4d8",
    text="#111113",
    muted="#5b5b63",
    line="#a1a1aa",
)
DARK = Theme(
    name="dark",
    panel="#111113",
    panel_border="#2b2b30",
    card="#1a1a1d",
    card_border="#37373d",
    text="#f5f5f6",
    muted="#a6a6af",
    line="#62626b",
)


class Typeface:
    def __init__(self, name: str, path: Path, variations: dict[str, float]) -> None:
        self.name = name
        face = hb.Face(hb.Blob.from_file_path(str(path)))
        self._units_per_em = face.upem
        self._font = hb.Font(face)
        self._font.set_variations(variations)

    def draw(
        self,
        text: str,
        x: float,
        y: float,
        size: float,
        fill: str,
        anchor: str = "start",
    ) -> str:
        buffer = hb.Buffer()
        buffer.add_str(text)
        buffer.guess_segment_properties()
        hb.shape(self._font, buffer, {"calt": False, "liga": False})
        scale = size / self._units_per_em
        glyphs = ""
        width = 0
        for glyph, position in zip(
            buffer.glyph_infos, buffer.glyph_positions, strict=True
        ):
            glyphs += f'<use href="#{self.name}{glyph.codepoint}" x="{width}"/>'
            width += position.x_advance
        x -= {"start": 0, "middle": width / 2, "end": width}[anchor] * scale
        return (
            f'<g transform="translate({x:.2f} {y:g}) scale({scale:.5f} {-scale:.5f})" '
            f'fill="{fill}">{glyphs}</g>'
        )

    def outline(self, glyph: int) -> str:
        pen = SVGPathPen(None, ntos=lambda value: str(round(value)))
        self._font.draw_glyph_with_pen(glyph, pen)
        return pen.getCommands()


@dataclass(frozen=True)
class Typefaces:
    title: Typeface
    body: Typeface
    mono: Typeface

    # Each letter is drawn once per image, and every use of it points to that outline.
    def define_glyphs(self, body: str) -> str:
        definitions = ""
        for typeface in (self.title, self.body, self.mono):
            used = set(re.findall(rf'href="#{typeface.name}(\d+)"', body))
            for glyph in sorted(int(glyph) for glyph in used):
                outline = typeface.outline(glyph=glyph)
                definitions += f'<path id="{typeface.name}{glyph}" d="{outline}"/>'
        return f"<defs>{definitions}</defs>"


def load_typefaces(fonts: Path) -> Typefaces:
    return Typefaces(
        title=Typeface(
            name="t", path=fonts / "Inter.ttf", variations={"wght": 620, "opsz": 18}
        ),
        body=Typeface(
            name="b", path=fonts / "Inter.ttf", variations={"wght": 430, "opsz": 14}
        ),
        mono=Typeface(
            name="m", path=fonts / "JetBrainsMono.ttf", variations={"wght": 500}
        ),
    )


def draw_mark(x: float, y: float, unit: float, fill: str) -> str:
    return (
        f'<path transform="translate({x} {y}) scale({unit})" fill="{fill}" '
        f'fill-rule="evenodd" d="{MARK}"/>'
    )


def svg(width: float, height: float, label: str, body: str) -> str:
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width:g}" '
        f'height="{height:g}" viewBox="0 0 {width:g} {height:g}" role="img" '
        f'aria-label="{label}">{body}</svg>\n'
    )


# Squares and 45 degree cuts only, to match the mark. Drawn on a 16 unit grid.
GLYPHS = {
    "listener": "M0 6H4V10H0ZM6 3L8 1L15 8L8 15L6 13L11 8Z",
    "agent": "M0 0H16V16H0ZM3 3V13H13V3ZM6 6H10V10H6Z",
    "handler": "M0 0H7V7H0ZM9 0H16V7H9ZM0 9H7V16H0ZM9 9H16V16H9ZM11 11V14H14V11Z",
    "plugin": "M0 0H7V9H16V16H0ZM10 0H16V6H10Z",
    "hook": "M8 0H13L9 6H14L4 16L6 9H2Z",
}


@dataclass(frozen=True)
class Item:
    title: str
    detail: str
    glyph: str = ""


CLIENTS = (
    Item(title="REPL client", detail="Interactive terminal"),
    Item(title="Agentic harness", detail="LLM with approvals"),
    Item(title="Python client", detail="Typed consortium.api"),
    Item(title="Your own tools", detail="REST, events or MCP"),
)
CORE = (
    Item(title="Access control", detail="Roles, permissions"),
    Item(title="Live events", detail="Pushed to clients"),
    Item(title="Repositories", detail="Shared team files"),
    Item(title="Database", detail="SQLite, PostgreSQL"),
)
EXTENSIONS = (
    Item(title="Listeners", detail="Speak a protocol", glyph="listener"),
    Item(title="Agents", detail="Define a build", glyph="agent"),
    Item(title="Agent handlers", detail="Add capabilities", glyph="handler"),
    Item(title="Plugins", detail="Run in the server", glyph="plugin"),
    Item(title="Event hooks", detail="React to events", glyph="hook"),
)


def draw_connector(theme: Theme, path: str) -> str:
    return (
        f'<path d="{path}" fill="none" stroke="{theme.line}" stroke-width="1.5"/>'
        f'<path class="p" d="{path}" fill="none" stroke="{RED}" stroke-width="3" '
        'pathLength="100"/>'
    )


def draw_box(x: float, y: float, width: float, height: float, theme: Theme) -> str:
    return (
        f'<rect x="{x:g}" y="{y:g}" width="{width:g}" height="{height:g}" rx="8" '
        f'fill="{theme.card}" stroke="{theme.card_border}"/>'
    )


def draw_pill(
    text: str, x: float, y: float, width: float, theme: Theme, typefaces: Typefaces
) -> str:
    return (
        f'<rect x="{x - width / 2:g}" y="{y - 13:g}" width="{width:g}" height="26" '
        f'rx="13" fill="{theme.card}" stroke="{theme.card_border}"/>'
    ) + typefaces.mono.draw(
        text=text, x=x, y=y + 4.5, size=13, fill=theme.text, anchor="middle"
    )


def draw_architecture(theme: Theme, typefaces: Typefaces) -> str:
    width, height = 880, 548
    # Hidden unless the reader accepts motion, so a still image shows plain lines.
    body = (
        "<style>.p{stroke-dasharray:14 200;stroke-dashoffset:15;opacity:0}"
        "@media (prefers-reduced-motion:no-preference){.p{opacity:1;"
        "animation:f 3.6s linear infinite}}"
        "@keyframes f{to{stroke-dashoffset:-101}}</style>"
    )

    column, gap = 204.5, 20
    centers = [1 + index * (column + gap) + column / 2 for index in range(4)]
    for center in centers:
        body += draw_connector(theme=theme, path=f"M{center:g} 69V112")
    # Agents reach the first listener tile. Remote providers reach the server's edge.
    body += draw_connector(theme=theme, path="M100 385V476")
    body += draw_connector(theme=theme, path="M694 476V406")
    body += draw_connector(theme=theme, path="M508 511H314")

    for item, center in zip(CLIENTS, centers, strict=True):
        body += draw_box(
            x=center - column / 2, y=1, width=column, height=68, theme=theme
        )
        body += typefaces.title.draw(
            text=item.title, x=center, y=31, size=17, fill=theme.text, anchor="middle"
        )
        body += typefaces.body.draw(
            text=item.detail, x=center, y=52, size=14, fill=theme.muted, anchor="middle"
        )

    body += (
        f'<rect x="1" y="112" width="878" height="294" rx="12" fill="{theme.panel}" '
        f'stroke="{theme.panel_border}"/>'
        f'<path fill="{RED}" d="M1 160V124A12 12 0 0 1 13 112H867A12 12 0 0 1 879 124'
        'V160Z"/>'
    )
    body += draw_mark(x=21, y=122, unit=1.75, fill="#fff")
    body += typefaces.title.draw(
        text="Consortium server", x=54, y=142, size=18, fill="#fff"
    )
    body += typefaces.mono.draw(
        text="REST / WebSocket / gRPC", x=859, y=141, size=14, fill="#fff", anchor="end"
    )

    for index, (item, center) in enumerate(zip(CORE, centers, strict=True)):
        body += typefaces.title.draw(
            text=item.title, x=center, y=194, size=16, fill=theme.text, anchor="middle"
        )
        body += typefaces.body.draw(
            text=item.detail,
            x=center,
            y=215,
            size=14,
            fill=theme.muted,
            anchor="middle",
        )
        if index:
            edge = center - column / 2 - gap / 2
            body += f'<path stroke="{theme.panel_border}" d="M{edge:g} 178V220"/>'
    body += f'<path stroke="{theme.panel_border}" d="M1 238H879"/>'

    body += typefaces.title.draw(
        text="Extensions", x=21, y=268, size=16, fill=theme.text
    )
    body += typefaces.body.draw(
        text="Swap any of these for your own", x=113, y=268, size=14, fill=theme.muted
    )
    tile = 158
    for index, item in enumerate(EXTENSIONS):
        x = 21 + index * (tile + 12)
        body += draw_box(x=x, y=285, width=tile, height=100, theme=theme)
        body += (
            f'<path transform="translate({x + 14} 299) scale(1.25)" fill="{RED}" '
            f'fill-rule="evenodd" d="{GLYPHS[item.glyph]}"/>'
        )
        body += typefaces.title.draw(
            text=item.title, x=x + 14, y=346, size=16, fill=theme.text
        )
        body += typefaces.body.draw(
            text=item.detail, x=x + 14, y=367, size=14, fill=theme.muted
        )

    body += draw_box(x=1, y=476, width=313, height=70, theme=theme)
    body += typefaces.title.draw(
        text="Connected agents", x=21, y=507, size=17, fill=theme.text
    )
    body += typefaces.body.draw(
        text="Written in any language", x=21, y=528, size=14, fill=theme.muted
    )
    body += draw_box(x=508, y=476, width=371, height=70, theme=theme)
    body += typefaces.title.draw(
        text="Remote providers", x=528, y=507, size=17, fill=theme.text
    )
    body += typefaces.body.draw(
        text="Listeners and generators on other hosts",
        x=528,
        y=528,
        size=14,
        fill=theme.muted,
    )

    for text, x, y, pill_width in (
        ("any protocol", 100, 441, 120),
        ("gRPC", 694, 441, 60),
        ("any protocol", 411, 511, 120),
    ):
        body += draw_pill(
            text=text, x=x, y=y, width=pill_width, theme=theme, typefaces=typefaces
        )
    return svg(
        width=width,
        height=height,
        label="Consortium architecture: clients, server, extensions and agents",
        body=typefaces.define_glyphs(body=body) + body,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate the architecture diagram.")
    parser.add_argument("fonts", type=Path, help="Folder that holds the two fonts.")
    typefaces = load_typefaces(fonts=parser.parse_args().fonts)
    for theme in (LIGHT, DARK):
        image = draw_architecture(theme=theme, typefaces=typefaces)
        path = ASSETS_DIRECTORY / f"architecture_{theme.name}.svg"
        path.write_text(image, encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
