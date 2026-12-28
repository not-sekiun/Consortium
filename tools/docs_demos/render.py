"""Renders a recording to an animated image, for places that cannot run the docs' player.

uv run tools/docs_demos/render.py tasking_agents demo.webp

The extension of the output chooses the format: .webp, .gif, .mp4 or .webm.
"""

import argparse
import json
import pathlib
import re
import uuid

from record import DEMOS, DEMOS_DIRECTORY, LAB, ROOT, docker

IMAGE = "consortium-docs-demos:video"

FONT_SIZE = 20
PADDING = 20
WINDOW_BAR = 40
# The size of a character of JetBrains Mono, relative to the font size.
CHARACTER_WIDTH = 0.6
LINE_HEIGHT = 1.32
# How long the last frame stays before the video starts again.
END_PAUSE = 2

COLORS = "black red green yellow blue magenta cyan white".split()


def theme() -> dict[str, str]:
    """The colors that the docs' player uses, in the form that VHS wants."""
    stylesheet = ROOT / "docs" / "stylesheets" / "terminal-demos.css"
    names = {str(number): name for number, name in enumerate(COLORS)}
    names |= {
        str(number + 8): f"bright{name.title()}" for number, name in enumerate(COLORS)
    }
    colors = re.findall(r"--term-color-(\w+): (#\w+);", stylesheet.read_text())
    return {names.get(key, key): value for key, value in colors}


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
Set BorderRadius 10
Set Width {round(width)}
Set Height {round(height)}
Set Framerate 20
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
        }.items():
            write = ["sh", "-c", f"cat > {name}"]
            docker("exec", "--interactive", container, *write, stdin=content)
        docker("exec", container, "vhs", "demo.tape")
        arguments.output.write_bytes(docker("exec", container, "cat", output))
    finally:
        docker("rm", "--force", container, check=False)


if __name__ == "__main__":
    main()
