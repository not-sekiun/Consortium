"""Renders a recording to an animated image, for places that cannot run the docs' player.

uv run tools/docs_demos/render.py harness_approval docs/assets/harness_demo.webp
uv run tools/docs_demos/render.py harness_approval docs/assets/harness_demo.webp --lossless

The extension of the output chooses the format: .webp, .gif, .mp4 or .webm.
For .webp, frames are encoded directly from Chromium PNGs with libwebp_anim (avoiding
double YUV 4:2:0 color washout) at --quality (default 85) or --lossless.
"""

import argparse
import json
import pathlib
import re
import uuid

from record import DEMOS, DEMOS_DIRECTORY, LAB, ROOT, docker

IMAGE = "consortium-docs-demos:video"

FONT_SIZE = 16
PADDING = 14
WINDOW_BAR = 42
BORDER_RADIUS = 16
FRAMERATE = 12
# The size of a character of JetBrains Mono, relative to the font size.
CHARACTER_WIDTH = 0.6
LINE_HEIGHT = 1.32
# How long the last frame stays before the video starts again.
END_PAUSE = 2.5

COLORS = "black red green yellow blue magenta cyan white".split()

# Wraps /usr/bin/ffmpeg inside the container so VHS's .webp output uses our chosen
# quality / lossless settings directly from Chromium's RGB PNG frames.
FFMPEG_WRAPPER = """#!/usr/bin/env python3
import os, sys

args = sys.argv[1:]
mode = os.environ.get("WEBP_MODE", "q85")
if any(a.endswith(".webp") for a in args):
    out = []
    i = 0
    while i < len(args):
        if args[i] in ("-quality", "-compression_level", "-loop"):
            i += 2
            continue
        if args[i].endswith(".webp"):
            if mode == "lossless":
                out.extend(["-lossless", "1", "-compression_level", "6", "-loop", "0", args[i]])
            else:
                out.extend(["-quality", mode, "-compression_level", "6", "-loop", "0", args[i]])
        else:
            out.append(args[i])
        i += 1
    args = out
os.execv("/usr/bin/ffmpeg", ["/usr/bin/ffmpeg", *args])
"""


def theme() -> dict[str, str]:
    """The colors that the docs' player uses, in the form that VHS wants."""
    stylesheet = ROOT / "docs" / "stylesheets" / "terminal-demos.css"
    names = {str(number): name for number, name in enumerate(COLORS)}
    names |= {
        str(number + 8): f"bright{name.title()}" for number, name in enumerate(COLORS)
    }
    colors = re.findall(r"--term-color-(\w+): (#\w+);", stylesheet.read_text())
    result = {names.get(key, key): value for key, value in colors}
    result["background"] = "#0b0c0f"
    return result


def tape(cast: bytes, output: str) -> str:
    header, *events = [json.loads(line) for line in cast.decode().splitlines()]
    width = header["width"] * FONT_SIZE * CHARACTER_WIDTH + 2 * PADDING
    height = header["height"] * FONT_SIZE * LINE_HEIGHT + 2 * PADDING + WINDOW_BAR
    # The recording starts while hidden, as a viewer would see the empty screen before it.
    return f"""
Output {output}
Set Shell bash
Set FontFamily "JetBrains Mono"
Set FontSize {FONT_SIZE}
Set Padding {PADDING}
Set WindowBar Colorful
Set WindowBarSize {WINDOW_BAR}
Set BorderRadius {BORDER_RADIUS}
Set Width {round(width)}
Set Height {round(height)}
Set Framerate {FRAMERATE}
Set CursorBlink false
Set Theme {json.dumps(theme())}
Hide
Type@0 "stty -echo -opost; clear; python3 play.py; sleep infinity"
Enter
Sleep 0.5
Show
Sleep {events[-1][0] + END_PAUSE:.1f}
"""


def main() -> None:
    parser = argparse.ArgumentParser(description="Render a recording to a video.")
    parser.add_argument("demo", choices=DEMOS, metavar="demo", help=", ".join(DEMOS))
    parser.add_argument("output", type=pathlib.Path)
    parser.add_argument(
        "--quality",
        type=int,
        default=85,
        help="WebP quality (1-100, default 85). Ignored when --lossless is set.",
    )
    parser.add_argument(
        "--lossless",
        action="store_true",
        help="Encode .webp with pixel-exact lossless RGBA (-lossless 1).",
    )
    arguments = parser.parse_args()

    cast = (DEMOS_DIRECTORY / f"{arguments.demo}_demo.cast").read_bytes()
    output = f"demo{arguments.output.suffix}"
    dockerfile = str(LAB / "video.Dockerfile")
    docker("build", "--quiet", "--tag", IMAGE, "--file", dockerfile, str(LAB))
    container = f"docs-demo-video-{uuid.uuid4().hex[:8]}"
    # fmt: off
    docker(
        "run", "--detach", "--name", container, "--network", "none",
        "--entrypoint", "sleep", IMAGE, "infinity",
    )
    # fmt: on
    try:
        for name, content in {
            "demo.cast": cast,
            "play.py": (LAB / "play.py").read_bytes(),
            "demo.tape": tape(cast=cast, output=output).encode(),
            "/usr/local/bin/ffmpeg": FFMPEG_WRAPPER.encode(),
        }.items():
            write = ["sh", "-c", f"cat > {name}"]
            docker("exec", "--interactive", container, *write, stdin=content)
        docker("exec", container, "chmod", "+x", "/usr/local/bin/ffmpeg")
        webp_mode = "lossless" if arguments.lossless else str(arguments.quality)
        docker("exec", "-e", f"WEBP_MODE={webp_mode}", container, "vhs", "demo.tape")
        arguments.output.write_bytes(docker("exec", container, "cat", output))
    finally:
        docker("rm", "--force", container, check=False)


if __name__ == "__main__":
    main()
