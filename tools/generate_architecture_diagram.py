#!/usr/bin/env python
"""Generate the light and dark architecture diagram of the docs.

Writes ``docs/assets/architecture_light.svg`` and
``docs/assets/architecture_dark.svg`` from a single shared layout. Run from the
repository root:

    uv run tools/generate_architecture_diagram.py
"""

from __future__ import annotations

import html
from dataclasses import dataclass
from pathlib import Path

SANS = "Inter,-apple-system,BlinkMacSystemFont,'Segoe UI',Helvetica,Arial,sans-serif"
MONO = (
    "'JetBrains Mono','SFMono-Regular',ui-monospace,Consolas,"
    "'Liberation Mono',Menlo,monospace"
)

# The docs show the diagram about 690 pixels wide, so text is drawn at 1.25 times the
# size it is read at.
W, H = 860, 876


@dataclass(frozen=True)
class Theme:
    name: str
    zone_fill: str
    zone_border: str
    zone_dot: str
    tile_fill: str
    tile_back_fill: str
    tile_border: str
    tile_back_border: str
    hero_fill: str
    hero_border: str
    icon_stroke: str
    hero_icon_stroke: str
    text: str
    muted: str
    kicker: str
    line: str
    pill_fill: str
    pill_border: str
    pill_text: str
    shadow_opacity: float


LIGHT = Theme(
    name="light",
    zone_fill="#fafafa",
    zone_border="#e4e4e7",
    zone_dot="#e4e4e7",
    tile_fill="#ffffff",
    tile_back_fill="#f4f4f5",
    tile_border="#d4d4d8",
    tile_back_border="#e4e4e7",
    hero_fill="#18181b",
    hero_border="#18181b",
    icon_stroke="#27272a",
    hero_icon_stroke="#fafafa",
    text="#18181b",
    muted="#71717a",
    kicker="#71717a",
    line="#a1a1aa",
    pill_fill="#ffffff",
    pill_border="#e4e4e7",
    pill_text="#52525b",
    shadow_opacity=0.06,
)

DARK = Theme(
    name="dark",
    zone_fill="#121212",
    zone_border="#262626",
    zone_dot="#242424",
    tile_fill="#171717",
    tile_back_fill="#101010",
    tile_border="#2e2e2e",
    tile_back_border="#242424",
    hero_fill="#f5f5f5",
    hero_border="#f5f5f5",
    icon_stroke="#e5e5e5",
    hero_icon_stroke="#0a0a0a",
    text="#f5f5f5",
    muted="#8a8a8a",
    kicker="#8a8a8a",
    line="#666666",
    pill_fill="#171717",
    pill_border="#2e2e2e",
    pill_text="#a3a3a3",
    shadow_opacity=0.0,
)


ICONS: dict[str, str] = {
    "terminal": (
        '<polyline points="4 17 10 11 4 5"/><line x1="12" y1="19" x2="20" y2="19"/>'
    ),
    "bot": (
        '<path d="M12 8V4H8"/>'
        '<rect width="16" height="12" x="4" y="8" rx="2"/>'
        '<path d="M2 14h2"/>'
        '<path d="M20 14h2"/>'
        '<path d="M15 13v2"/>'
        '<path d="M9 13v2"/>'
    ),
    "exchange": (
        '<path d="M8 3 4 7l4 4"/>'
        '<path d="M4 7h16"/>'
        '<path d="M16 21l4-4-4-4"/>'
        '<path d="M20 17H4"/>'
    ),
    "layers": (
        '<path d="m12.83 2.18a2 2 0 0 0-1.66 0L2.6 6.08a1 1 0 0 0 0 1.83'
        'l8.58 3.91a2 2 0 0 0 1.66 0l8.58-3.9a1 1 0 0 0 0-1.83Z"/>'
        '<path d="m22 17.65-9.17 4.16a2 2 0 0 1-1.66 0L2 17.65"/>'
        '<path d="m22 12.65-9.17 4.16a2 2 0 0 1-1.66 0L2 12.65"/>'
    ),
    "blocks": (
        '<rect width="7" height="7" x="14" y="3" rx="1"/>'
        '<path d="M10 21V8a1 1 0 0 0-1-1H4a1 1 0 0 0-1 1v12a1 1 0 0 0 1 1h12'
        'a1 1 0 0 0 1-1v-5a1 1 0 0 0-1-1H3"/>'
    ),
    "database": (
        '<ellipse cx="12" cy="5" rx="9" ry="3"/>'
        '<path d="M3 5V19A9 3 0 0 0 21 19V5"/>'
        '<path d="M3 12A9 3 0 0 0 21 12"/>'
    ),
    "network": (
        '<rect x="16" y="16" width="6" height="6" rx="1"/>'
        '<rect x="2" y="16" width="6" height="6" rx="1"/>'
        '<rect x="9" y="2" width="6" height="6" rx="1"/>'
        '<path d="M5 16v-3a1 1 0 0 1 1-1h12a1 1 0 0 1 1 1v3"/>'
        '<path d="M12 12V8"/>'
    ),
    "package": (
        '<path d="m7.5 4.27 9 5.15"/>'
        '<path d="M21 8a2 2 0 0 0-1-1.73l-7-4a2 2 0 0 0-2 0l-7 4'
        "A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.73l7 4a2 2 0 0 0 2 0l7-4"
        'A2 2 0 0 0 21 16Z"/>'
        '<path d="m3.3 7 8.7 5 8.7-5"/>'
        '<path d="M12 22V12"/>'
    ),
    "radio": (
        '<path d="M4.9 19.1C1 15.2 1 8.8 4.9 4.9"/>'
        '<path d="M7.8 16.2c-2.3-2.3-2.3-6.1 0-8.5"/>'
        '<circle cx="12" cy="12" r="2"/>'
        '<path d="M16.2 7.8c2.3 2.3 2.3 6.1 0 8.5"/>'
        '<path d="M19.1 4.9C23 8.8 23 15.1 19.1 19"/>'
    ),
    "command": (
        '<path d="M15 6v12a3 3 0 1 0 3-3H6a3 3 0 1 0 3 3V6a3 3 0 1 0-3 3h12a3 3 0 1 0-3-3"/>'
    ),
    "laptop": (
        '<path d="M20 16V7a2 2 0 0 0-2-2H6a2 2 0 0 0-2 2v9m16 0H4m16 0 '
        '1.28 2.55a1 1 0 0 1-.9 1.45H3.62a1 1 0 0 1-.9-1.45L4 16"/>'
    ),
    "server": (
        '<rect width="20" height="8" x="2" y="2" rx="2" ry="2"/>'
        '<rect width="20" height="8" x="2" y="14" rx="2" ry="2"/>'
        '<line x1="6" x2="6.01" y1="6" y2="6"/>'
        '<line x1="6" x2="6.01" y1="18" y2="18"/>'
    ),
    "cpu": (
        '<rect width="16" height="16" x="4" y="4" rx="2"/>'
        '<rect width="6" height="6" x="9" y="9" rx="1"/>'
        '<path d="M15 2v2"/><path d="M15 20v2"/>'
        '<path d="M2 15h2"/><path d="M2 9h2"/>'
        '<path d="M20 15h2"/><path d="M20 9h2"/>'
        '<path d="M9 2v2"/><path d="M9 20v2"/>'
    ),
}

# Monochrome brand marks rendered filled with the theme's icon color:
# maps icon name -> (path d, source viewBox size, optical scale vs icon_size).
FILLED_ICONS: dict[str, tuple[str, float, float]] = {
    # IBM Carbon `logo--python` (Apache 2.0 / SVGRepo 340611), viewBox="0 0 32 32"
    "python": (
        "M15.8351,2a19.0717,19.0717,0,0,0-3.192.2725"
        "c-2.8268.4994-3.34,1.5447-3.34,3.4723V8.2909h6.68V9.14H6.7962"
        "a4.1708,4.1708,0,0,0-4.173,3.3867,12.4855,12.4855,0,0,0,0,6.7889"
        "c.4748,1.9776,1.6088,3.3867,3.55,3.3867H8.47V19.65"
        "a4.2449,4.2449,0,0,1,4.173-4.15h6.6721a3.3654,3.3654,0,0,0,3.34-3.3944"
        "V5.745a3.729,3.729,0,0,0-3.34-3.4723A20.8377,20.8377,0,0,0,15.8351,2Z"
        "M12.2226,4.0478a1.2731,1.2731,0,1,1-1.2534,1.2768"
        "A1.2675,1.2675,0,0,1,12.2226,4.0478Z"
        "M23.4882,9.14v2.9663a4.2843,4.2843,0,0,1-4.173,4.2352H12.6431"
        "a3.4077,3.4077,0,0,0-3.34,3.3945v6.3607"
        "c0,1.81,1.5742,2.8751,3.34,3.3945a11.1762,11.1762,0,0,0,6.6721,0"
        "c1.6817-.4869,3.34-1.4668,3.34-3.3945V23.55H15.983v-.8486H25.9951"
        "c1.9414,0,2.6648-1.3542,3.34-3.3867a11.4642,11.4642,0,0,0,0-6.7889"
        "c-.48-1.9327-1.3961-3.3867-3.34-3.3867Z"
        "M19.7356,25.2476a1.2731,1.2731,0,1,1-1.2534,1.269"
        "A1.2607,1.2607,0,0,1,19.7356,25.2476Z",
        32.0,
        1.1,
    ),
    # Simple Icons `claudecode` (CC0 1.0), viewBox="0 0 24 24"
    "claudecode": (
        "M21 10.5h3v3h-3v3h-1.5v3H18v-3h-1.5v3H15v-3H9v3H7.5v-3H6v3H4.5v-3"
        "H3v-3H0v-3h3v-6h18Zm-15 0h1.5v-3H6Zm10.5 0H18v-3h-1.5z",
        24.0,
        1.05,
    ),
    # Simple Icons `modelcontextprotocol` (CC0 1.0), viewBox="0 0 24 24"
    "mcp": (
        "M13.85 0a4.16 4.16 0 0 0-2.95 1.217L1.456 10.66a.835.835 0 0 0 0 1.18"
        ".835.835 0 0 0 1.18 0l9.442-9.442a2.49 2.49 0 0 1 3.541 0 2.49 2.49 0 "
        "0 1 0 3.541L8.59 12.97l-.1.1a.835.835 0 0 0 0 1.18.835.835 0 0 0 1.18 "
        "0l.1-.098 7.03-7.034a2.49 2.49 0 0 1 3.542 0l.049.05a2.49 2.49 0 0 1 "
        "0 3.54l-8.54 8.54a1.96 1.96 0 0 0 0 2.755l1.753 1.753a.835.835 0 0 0 "
        "1.18 0 .835.835 0 0 0 0-1.18l-1.753-1.753a.266.266 0 0 1 0-.394"
        "l8.54-8.54a4.185 4.185 0 0 0 0-5.9l-.05-.05a4.16 4.16 0 0 0-2.95-1.218"
        "c-.2 0-.401.02-.6.048a4.17 4.17 0 0 0-1.17-3.552A4.16 4.16 0 0 0 "
        "13.85 0m0 3.333a.84.84 0 0 0-.59.245L6.275 10.56a4.186 4.186 0 0 0 "
        "0 5.902 4.186 4.186 0 0 0 5.902 0L19.16 9.48a.835.835 0 0 0 0-1.18"
        ".835.835 0 0 0-1.18 0l-6.985 6.984a2.49 2.49 0 0 1-3.54 0 2.49 2.49 0 "
        "0 1 0-3.54l6.983-6.985a.835.835 0 0 0 0-1.18.84.84 0 0 0-.59-.245",
        24.0,
        0.92,
    ),
}


def esc(value: str) -> str:
    return html.escape(value, quote=True)


def text_el(
    x: float,
    y: float,
    value: str,
    size: float,
    fill: str,
    weight: str = "400",
    anchor: str = "start",
    font: str = SANS,
    spacing: float | None = None,
) -> str:
    extra = f' letter-spacing="{spacing}"' if spacing is not None else ""
    return (
        f'<text x="{x:.1f}" y="{y:.1f}" font-family="{font}" '
        f'font-size="{size}" font-weight="{weight}" fill="{fill}" '
        f'text-anchor="{anchor}"{extra}>{esc(value)}</text>'
    )


def icon_tile(
    cx: float,
    cy: float,
    icon_name: str,
    theme: Theme,
    size: float = 48.0,
    icon_size: float = 22.0,
    stacked: bool = False,
    hero: bool = False,
) -> str:
    half = size / 2
    x = cx - half
    y = cy - half
    rx = round(size * 0.25, 1)
    parts: list[str] = []

    if stacked:
        offset = 4.0 if size <= 42.0 else 5.0
        parts.append(
            f'<rect x="{x + offset:.1f}" y="{y - offset:.1f}" width="{size:.1f}" '
            f'height="{size:.1f}" rx="{rx}" fill="{theme.tile_back_fill}" '
            f'stroke="{theme.tile_back_border}" stroke-width="1.15"/>'
        )

    fill = theme.hero_fill if hero else theme.tile_fill
    border = theme.hero_border if hero else theme.tile_border
    stroke = theme.hero_icon_stroke if hero else theme.icon_stroke
    filt = (
        f' filter="url(#tile_shadow_{theme.name})"' if theme.shadow_opacity > 0 else ""
    )

    parts.append(
        f'<rect x="{x:.1f}" y="{y:.1f}" width="{size:.1f}" height="{size:.1f}" '
        f'rx="{rx}" fill="{fill}" stroke="{border}" stroke-width="1.25"{filt}/>'
    )

    if icon_name in FILLED_ICONS:
        path_d, viewbox_size, optical_scale = FILLED_ICONS[icon_name]
        logo_size = icon_size * optical_scale
        logo_scale = logo_size / viewbox_size
        lx = cx - logo_size / 2
        ly = cy - logo_size / 2
        parts.append(
            f'<g transform="translate({lx:.2f},{ly:.2f}) scale({logo_scale:.4f})">'
            f'<path fill="{stroke}" d="{path_d}"/>'
            "</g>"
        )
    else:
        scale = icon_size / 24.0
        ix = cx - icon_size / 2
        iy = cy - icon_size / 2
        sw = round(1.65 / scale, 2)
        parts.append(
            f'<g transform="translate({ix:.2f},{iy:.2f}) scale({scale:.4f})" '
            f'fill="none" stroke="{stroke}" stroke-width="{sw}" '
            f'stroke-linecap="round" stroke-linejoin="round">'
            f"{ICONS[icon_name]}</g>"
        )
    return "".join(parts)


# An icon with its title and details centered below it.
def draw_node(
    cx: float,
    cy: float,
    icon_name: str,
    title: str,
    details: tuple[str, ...],
    theme: Theme,
    size: float = 46.0,
    icon_size: float = 22.0,
    title_y: float | None = None,
    stacked: bool = False,
    hero: bool = False,
) -> str:
    y = cy + size / 2 + 21 if title_y is None else title_y
    body = icon_tile(
        cx=cx,
        cy=cy,
        icon_name=icon_name,
        theme=theme,
        size=size,
        icon_size=icon_size,
        stacked=stacked,
        hero=hero,
    )
    body += text_el(
        x=cx,
        y=y,
        value=title,
        size=16,
        fill=theme.text,
        weight="600",
        anchor="middle",
    )
    for index, detail in enumerate(details):
        body += text_el(
            x=cx,
            y=y + 18 + 17 * index,
            value=detail,
            size=12.5,
            fill=theme.muted,
            anchor="middle",
            font=MONO,
        )
    return body


# An icon with its title and detail to the right of it.
def draw_agent(cx: float, icon_name: str, title: str, detail: str, theme: Theme) -> str:
    cy = 838.0
    return (
        icon_tile(
            cx=cx, cy=cy, icon_name=icon_name, theme=theme, size=44.0, icon_size=21.0
        )
        + text_el(
            x=cx + 34, y=cy - 2, value=title, size=16, fill=theme.text, weight="600"
        )
        + text_el(
            x=cx + 34, y=cy + 16, value=detail, size=12.5, fill=theme.muted, font=MONO
        )
    )


def draw_pill(cx: float, cy: float, label: str, theme: Theme) -> str:
    width = len(label) * 7.2 + 20
    return (
        f'<rect x="{cx - width / 2:.1f}" y="{cy - 12:g}" width="{width:.1f}" '
        f'height="24" rx="12" fill="{theme.pill_fill}" stroke="{theme.pill_border}"/>'
    ) + text_el(
        x=cx,
        y=cy + 4.2,
        value=label,
        size=12,
        fill=theme.pill_text,
        weight="500",
        anchor="middle",
        font=MONO,
    )


def draw_kicker(
    x: float, y: float, label: str, theme: Theme, anchor: str = "start"
) -> str:
    return text_el(
        x=x,
        y=y,
        value=label,
        size=11.5,
        fill=theme.kicker,
        weight="600",
        anchor=anchor,
        font=MONO,
        spacing=1.5,
    )


def draw_zone(
    x: float, y: float, width: float, height: float, theme: Theme, dashed: bool
) -> str:
    dashes = ' stroke-dasharray="4 4"' if dashed else ""
    return (
        f'<rect x="{x:g}" y="{y:g}" width="{width:g}" height="{height:g}" rx="16" '
        f'fill="{theme.zone_fill}" stroke="{theme.zone_border}" '
        f'stroke-width="1.2"{dashes}/>'
    )


def draw_wire(
    path: str,
    theme: Theme,
    start_arrow: bool = False,
    end_arrow: bool = True,
    dashed: bool = False,
) -> str:
    dashes = ' stroke-dasharray="4 4"' if dashed else ""
    start = f' marker-start="url(#arrow_start_{theme.name})"' if start_arrow else ""
    end = f' marker-end="url(#arrow_end_{theme.name})"' if end_arrow else ""
    return (
        f'<path d="{path}" fill="none" stroke="{theme.line}" stroke-width="1.5"'
        f"{dashes}{start}{end}/>"
    )


def draw_marker(name: str, tip: float, path: str, theme: Theme) -> str:
    return (
        f'<marker id="{name}_{theme.name}" viewBox="0 0 10 10" refX="{tip}" refY="5" '
        f'markerWidth="7" markerHeight="7" orient="auto"><path d="{path}" fill="none" '
        f'stroke="{theme.line}" stroke-width="1.5" stroke-linecap="round" '
        'stroke-linejoin="round"/></marker>'
    )


def draw_definitions(theme: Theme) -> str:
    body = draw_marker(
        name="arrow_start", tip=2.8, path="M 8 1.8 L 2.8 5 L 8 8.2", theme=theme
    )
    body += draw_marker(
        name="arrow_end", tip=7.2, path="M 2 1.8 L 7.2 5 L 2 8.2", theme=theme
    )
    body += (
        f'<pattern id="dots_{theme.name}" width="16" height="16" '
        f'patternUnits="userSpaceOnUse"><circle cx="8" cy="8" r="0.9" '
        f'fill="{theme.zone_dot}"/></pattern>'
    )
    if theme.shadow_opacity > 0:
        body += (
            f'<filter id="tile_shadow_{theme.name}" x="-15%" y="-15%" width="130%" '
            'height="135%"><feDropShadow dx="0" dy="1.5" stdDeviation="2.2" '
            f'flood-color="#000000" flood-opacity="{theme.shadow_opacity}"/></filter>'
        )
    return f"<defs>{body}</defs>"


def build(theme: Theme) -> str:
    # The centers of the four columns. Remote providers has two smaller ones in the last.
    first, second, third, fourth = 110.0, 323.0, 537.0, 750.0
    remote_generators, remote_listeners = 697.0, 804.0

    body = draw_zone(x=1, y=196, width=858, height=340, theme=theme, dashed=False)
    body += (
        '<rect x="2" y="197" width="856" height="338" rx="15" '
        f'fill="url(#dots_{theme.name})"/>'
    )
    body += draw_zone(x=643, y=584, width=216, height=132, theme=theme, dashed=True)
    body += draw_zone(x=1, y=778, width=858, height=97, theme=theme, dashed=True)
    for x, y, label, anchor in (
        (1, 14, "CLIENTS & HARNESSES", "start"),
        (20, 222, "CONSORTIUM SERVER", "start"),
        (1, 566, "OPERATIONS", "start"),
        (fourth + 1, 606, "REMOTE PROVIDERS", "middle"),
        (W / 2, 801, "AGENTS / IMPLANTS", "middle"),
    ):
        body += draw_kicker(x=x, y=y, label=label, theme=theme, anchor=anchor)

    # Clients to the server. The outer two join the line in the middle.
    for x, turn in ((first, 10), (third, -10)):
        body += draw_wire(
            path=f"M {x} 126 V 136 Q {x} 146 {x + turn} 146 H {second - turn} "
            f"Q {second} 146 {second} 156",
            theme=theme,
            end_arrow=False,
        )
    for x, label in ((second, "API"), (fourth, "MCP")):
        body += draw_wire(path=f"M {x} 126 V 235", theme=theme)
        body += draw_pill(cx=x, cy=173, label=label, theme=theme)

    # Inside the server. The line to the gRPC server passes over the extensions.
    body += draw_wire(path=f"M {fourth - 28} 262 H {second + 28}", theme=theme)
    body += draw_pill(cx=(second + fourth) / 2, cy=262, label="tool calls", theme=theme)
    body += draw_wire(path=f"M {second} 353 V 397", theme=theme, start_arrow=True)
    body += draw_wire(path=f"M {second - 33} 430 H {first + 28}", theme=theme)
    body += draw_wire(path=f"M {second + 33} 430 H {third - 28}", theme=theme)
    body += draw_wire(
        path=f"M 430 430 V 386 Q 430 376 440 376 H {fourth - 10} "
        f"Q {fourth} 376 {fourth} 386 V 403",
        theme=theme,
    )

    # The server to the operations.
    body += draw_wire(path=f"M {second} 525 V 614", theme=theme, start_arrow=True)
    for x, turn in ((first, 10), (third, -10)):
        body += draw_wire(
            path=f"M {second} 582 Q {second} 592 {second - turn} 592 H {x + turn} "
            f"Q {x} 592 {x} 602 V 614",
            theme=theme,
        )
    body += draw_pill(cx=second, cy=562, label="local", theme=theme)
    body += draw_wire(path=f"M {fourth} 525 V 581", theme=theme, start_arrow=True)
    body += draw_pill(cx=fourth, cy=556, label="gRPC", theme=theme)

    # The operations to the agents.
    for x, top, label, both_ways, dashed in (
        (first, 712, "builds", False, True),
        (second, 712, "tasks", True, True),
        (third, 712, "C2", True, False),
        (remote_generators, 719, "builds", False, True),
        (remote_listeners, 719, "C2", True, False),
    ):
        body += draw_wire(
            path=f"M {x} {top} V 775",
            theme=theme,
            start_arrow=both_ways,
            dashed=dashed,
        )
        body += draw_pill(cx=x, cy=746, label=label, theme=theme)

    for x, icon_name, title, detail, stacked in (
        (first, "terminal", "REPL Clients", "Multiplayer TUI", True),
        (second, "python", "Python Client", "consortium.api", False),
        (third, "bot", "Agentic Harness", "Built-in · LangGraph", False),
        (fourth, "claudecode", "AI Harnesses", "Claude · Codex · Cursor", True),
    ):
        body += draw_node(
            cx=x,
            cy=54,
            icon_name=icon_name,
            title=title,
            details=(detail,),
            theme=theme,
            stacked=stacked,
        )
    for x, y, icon_name, title, details in (
        (
            second,
            262,
            "exchange",
            "REST & WS API",
            ("Events · Channels", "OpenAPI · Auth"),
        ),
        (fourth, 262, "mcp", "MCP Server", ("Mounted at /mcp", "by a plugin")),
        (
            first,
            430,
            "database",
            "Storage",
            ("SQLite · PostgreSQL", "Repos · Ext. Store"),
        ),
        (
            third,
            430,
            "blocks",
            "Extensions",
            ("Plugins · Hooks · Handlers", "Local Agents · Listeners"),
        ),
        (
            fourth,
            430,
            "network",
            "gRPC Server",
            ("Remote Providers", "Protobuf · Streams"),
        ),
    ):
        body += draw_node(
            cx=x,
            cy=y,
            icon_name=icon_name,
            title=title,
            details=details,
            theme=theme,
            # Level with the title below the larger icon in the same row.
            title_y=480 if y == 430 else None,
        )
    body += draw_node(
        cx=second,
        cy=430,
        icon_name="layers",
        title="Core & Framework",
        details=("Services · Event Bus", "ExtensionServices"),
        theme=theme,
        size=58.0,
        icon_size=27.0,
        title_y=480,
        hero=True,
    )
    for x, icon_name, title, detail in (
        (first, "package", "Generators", "Templates · Payloads"),
        (second, "command", "Agent Handlers", "Capabilities · Shared"),
        (third, "radio", "Listeners", "HTTP · WS · Custom"),
        (remote_generators, "package", "Generators", "Any language"),
        (remote_listeners, "radio", "Listeners", "Any language"),
    ):
        body += draw_node(
            cx=x,
            cy=640,
            icon_name=icon_name,
            title=title,
            details=(detail,),
            theme=theme,
            size=44.0,
            stacked=True,
        )
    for x, icon_name, title, detail in (
        (112, "laptop", "Python", "Built-in · Eula"),
        (387, "server", "Golang", "Built-in · Eula"),
        (672, "cpu", "Custom", "Any language"),
    ):
        body += draw_agent(
            cx=x, icon_name=icon_name, title=title, detail=detail, theme=theme
        )

    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}" '
        f'height="{H}" role="img" aria-label="Consortium architecture diagram">'
        f"{draw_definitions(theme=theme)}{body}</svg>\n"
    )


def main() -> None:
    assets = Path(__file__).resolve().parents[1] / "docs" / "assets"
    for theme in (LIGHT, DARK):
        path = assets / f"architecture_{theme.name}.svg"
        path.write_text(build(theme=theme), encoding="utf-8", newline="\n")
        print(f"wrote {path}")


if __name__ == "__main__":
    main()
