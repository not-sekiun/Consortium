import os
import subprocess
import sys

import pytest

from consortium.cli.ui import theme

# https://no-color.org: any value turns color off, except an empty one.
NO_COLOR_VALUES = [(None, True), ("", True), ("1", False), ("0", False)]


@pytest.mark.parametrize(("value", "colored"), NO_COLOR_VALUES)
def test_menus_follow_no_color(monkeypatch, value, colored):
    monkeypatch.delenv("NO_COLOR", raising=False)
    if value is not None:
        monkeypatch.setenv("NO_COLOR", value)

    assert theme.menu_style() is (theme.MENU_STYLE if colored else theme.PLAIN_STYLE)


@pytest.mark.parametrize(("value", "colored"), [("", True), ("1", False)])
def test_command_output_follows_no_color(value, colored):
    # In a process of its own, because the console is made when the module is imported.
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "from consortium.cli.output import stdout_console\n"
            "print(stdout_console.color_system is not None)",
        ],
        env=os.environ | {"FORCE_COLOR": "1", "NO_COLOR": value},
        capture_output=True,
        text=True,
        check=True,
    )

    assert result.stdout.strip() == str(colored)
