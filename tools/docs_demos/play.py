"""Plays demo.cast in the terminal that VHS films. render.py runs it in the container.

`asciinema play` does not work there. The programs in a recording ask the terminal questions, such
as where the cursor is, and it takes the answers for keys and skips ahead.
"""

import json
import pathlib
import sys
import time

lines = pathlib.Path("demo.cast").read_text(encoding="utf-8").splitlines()
start = time.monotonic()
for moment, _, output in map(json.loads, lines[1:]):
    time.sleep(max(0, start + moment - time.monotonic()))
    sys.stdout.write(output)
    sys.stdout.flush()
