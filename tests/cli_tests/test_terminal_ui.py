import argparse
import io
from types import SimpleNamespace

import pytest
from prompt_toolkit.application import create_app_session
from prompt_toolkit.data_structures import Size
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput
from prompt_toolkit.output.vt100 import Vt100_Output
from rich.console import Console
from rich.text import Text

from consortium.cli import output
from consortium.cli.commands import extension
from consortium.cli.ui import widgets


def terminal(monkeypatch, width=80, color=True):
    stream = io.StringIO()
    monkeypatch.setenv("TERM", "xterm-256color")
    console = Console(
        file=stream,
        width=width,
        force_terminal=True,
        legacy_windows=False,
        color_system="standard" if color else None,
        no_color=not color,
    )
    monkeypatch.setattr(output, "stdout_console", console)
    return stream


def render_extensions():
    extension.render_result(
        arguments=argparse.Namespace(extension_command="list"),
        result=[
            SimpleNamespace(
                identifier="plugins/[test]",
                extension_type="plugin",
                valid=True,
                enabled=True,
                error=None,
                bundle=None,
            ),
            SimpleNamespace(
                identifier="other/example",
                extension_type=None,
                valid=False,
                enabled=False,
                error="Bad [type]",
                bundle=None,
            ),
        ],
    )


def test_extension_table_preserves_literal_names_and_errors(monkeypatch):
    stream = terminal(monkeypatch=monkeypatch)
    render_extensions()
    text = Text.from_ansi(stream.getvalue()).plain
    # Square brackets are shown as typed, not read as rich markup.
    assert "plugins/[test]" in text and "Bad [type]" in text
    assert "enabled" in text and "invalid" in text and "unknown" in text


@pytest.mark.parametrize(
    ("keys", "expected"), [("\r", False), ("y", True), ("\x1b", None)]
)
def test_danger_confirmation_defaults_to_no(monkeypatch, keys, expected):
    monkeypatch.setattr(widgets, "is_interactive_tty", lambda: True)
    with (
        create_pipe_input() as pipe,
        create_app_session(input=pipe, output=DummyOutput()),
    ):
        pipe.send_text(keys)
        answer = widgets.confirm(message="Delete file?", default=False, danger=True)
    assert answer is expected


@pytest.mark.parametrize("menu", ["confirm", "select", "browse"])
def test_menus_show_the_text_of_others_escaped(monkeypatch, menu):
    monkeypatch.setattr(widgets, "is_interactive_tty", lambda: True)
    hostile = "annual\u202efdp.exe\nsecond"
    stream = io.StringIO()
    screen = Vt100_Output(stream, lambda: Size(rows=40, columns=100), term="xterm")
    with create_pipe_input() as pipe, create_app_session(input=pipe, output=screen):
        pipe.send_text("\x03")
        if menu == "confirm":
            widgets.confirm(message=f"Delete '{hostile}'?")
        elif menu == "select":
            widgets.select_one(message=hostile, options=[(1, hostile)])
        else:
            items = [widgets.BrowserItem(id="a", label=hostile, detail=hostile)]
            widgets.run_list_browser(
                message=hostile, items=items, state=widgets.BrowserState()
            )

    assert "\u202e" not in stream.getvalue()
    assert r"annual\u202efdp.exe" in stream.getvalue()
