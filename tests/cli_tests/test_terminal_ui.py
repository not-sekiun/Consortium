import argparse
import io
import sys
from types import SimpleNamespace

import pytest
from prompt_toolkit.application import create_app_session
from prompt_toolkit.formatted_text import fragment_list_to_text
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput
from rich.cells import cell_len
from rich.console import Console
from rich.text import Text

from consortium.cli import output
from consortium.cli.commands import extension, repo
from consortium.cli.ui import theme, widgets
from consortium.cli.ui.widgets import BrowserItem, BrowserState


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


def fresh_console(monkeypatch):
    # stdout_console is built once at import from the environment, so building a new
    # one is the only way to see how it reads NO_COLOR and TERM in-process.
    monkeypatch.setattr(output, "stdout_console", output._console())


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
            ),
            SimpleNamespace(
                identifier="other/example",
                extension_type=None,
                valid=False,
                enabled=False,
                error="Bad [type]",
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


@pytest.mark.parametrize("width", [48, 80, 120])
def test_repository_table_keeps_ids_intact(monkeypatch, width):
    stream = terminal(monkeypatch=monkeypatch, width=width, color=False)
    resource_id = "bbdc19de-1122-3344-5566-5199bbdc19de"
    repo.render_result(
        arguments=argparse.Namespace(repo_command="list", repository="assets"),
        result=[
            SimpleNamespace(
                name="a-very-long-document-name.txt",
                status="tracked",
                size=24000,
                resource_id=resource_id,
            )
        ],
    )
    text = stream.getvalue()
    assert resource_id in text
    assert "tracked" in text and "24.0 kB" in text
    assert max(map(cell_len, text.splitlines())) <= width


def test_no_color_keeps_layout_without_ansi(monkeypatch, capsys):
    monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.setenv("TERM", "xterm")
    monkeypatch.setenv("FORCE_COLOR", "1")
    monkeypatch.setenv("COLUMNS", "80")
    fresh_console(monkeypatch=monkeypatch)
    render_extensions()
    text = capsys.readouterr().out
    # Still the table layout (it has a header row), with no escape sequences at all.
    assert "Manifest" in text and "enabled" in text and "invalid" in text
    assert "\x1b" not in text
    assert theme.menu_style().get_attrs_for_style_str("class:enabled").color == ""


def test_dumb_terminal_uses_plain_lines_and_direct_command_hint(monkeypatch, capsys):
    monkeypatch.setenv("TERM", "dumb")
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    fresh_console(monkeypatch=monkeypatch)
    render_extensions()
    lines = capsys.readouterr().out.splitlines()
    # One plain line per extension, its error beneath it, and no table header.
    assert lines[0].startswith("plugins/[test]") and "enabled" in lines[0]
    assert lines[1].startswith("other/example") and "invalid" in lines[1]
    assert "Bad [type]" in lines[2]
    assert not any("Manifest" in line for line in lines)
    with pytest.raises(output.CLIUsageError, match="extension list"):
        widgets.require_interactive_tty(direct_command_hint="Use extension list.")


def test_browser_resize_keeps_cursor_status_and_shortcuts_visible():
    items = [
        BrowserItem(
            id=str(i),
            label=f"projects/\u8a66\u9a13/long-shared-prefix/{i}.txt",
            category="tracked",
            detail="file  20 kB",
            status="tracked",
        )
        for i in range(20)
    ]
    state = BrowserState(cursor_id="19", selected_ids={"19"}, search="TRACKED")
    for width in (80, 34):
        # The browser only renders into the terminal, so there is no public accessor
        # for its text; the view the prompt renders from is the narrowest seam.
        fragments = widgets._browser_view(
            message="Assets",
            items=items,
            state=state,
            width=width,
            height=10,
            max_visible=15,
        )
        lines = fragment_list_to_text(fragments).splitlines()
        assert len(lines) <= 10
        assert max(map(cell_len, lines)) <= width
        cursor = [line for line in lines if line.startswith("> [x]")]
        assert len(cursor) == 1 and "19.txt" in cursor[0] and "tracked" in cursor[0]
        assert "1 selected" in lines[0]
        for key, action in theme.HELP_BROWSER:
            assert any(f"{key} {action}" in line for line in lines)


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
