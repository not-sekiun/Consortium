import io
import os
import sys

import pytest

from consortium.terminal.support import use_color, use_unicode


@pytest.mark.parametrize(
    ("platform", "encoding", "environment", "supported"),
    [
        ("linux", "utf-8", {"TERM": "xterm-256color"}, True),
        ("linux", "utf-8", {}, True),
        ("linux", "ascii", {"TERM": "xterm-256color", "LANG": "C.UTF-8"}, False),
        ("linux", "utf-8", {"TERM": "dumb"}, False),
        ("linux", "utf-8", {"TERM": "unknown"}, False),
        ("linux", "utf-8", {"TERM": "linux"}, False),
        ("win32", "utf-8", {}, False),  # The legacy console
        ("win32", "utf-8", {"WT_SESSION": "1"}, True),
        ("win32", "utf-8", {"TERM_PROGRAM": "vscode"}, True),
        ("win32", "utf-8", {"TERM": "xterm"}, True),  # mintty
        ("win32", "utf-8", {"WT_SESSION": "1", "TERM": "dumb"}, False),
        ("win32", "cp1252", {"WT_SESSION": "1"}, False),  # Sent to a file or a pipe
    ],
)
def test_unicode_needs_an_encoding_and_a_terminal_that_can_show_it(
    monkeypatch, platform, encoding, environment, supported
):
    with monkeypatch.context() as patch:
        patch.setattr(os, "environ", environment)
        patch.setattr(sys, "platform", platform)
        patch.setattr(sys, "stdout", io.TextIOWrapper(io.BytesIO(), encoding=encoding))
        result = use_unicode(setting="auto")

    assert result is supported


@pytest.mark.parametrize(
    ("setting", "encoding", "term", "supported"),
    [
        ("ascii", "utf-8", "xterm-256color", False),
        ("unicode", "utf-8", "dumb", True),
        ("unicode", "ascii", "xterm-256color", False),  # Would not reach the terminal
    ],
)
def test_the_symbols_setting_goes_before_the_terminal(
    monkeypatch, setting, encoding, term, supported
):
    monkeypatch.setenv("TERM", term)
    with monkeypatch.context() as patch:
        patch.setattr(sys, "stdout", io.TextIOWrapper(io.BytesIO(), encoding=encoding))
        result = use_unicode(setting=setting)

    assert result is supported


class _Output(io.StringIO):
    def __init__(self, is_terminal: bool):
        super().__init__()
        self._is_terminal = is_terminal

    def isatty(self) -> bool:
        return self._is_terminal


@pytest.mark.parametrize(
    ("setting", "is_terminal", "environment", "colored"),
    [
        ("auto", True, {}, True),
        ("auto", False, {}, False),
        ("auto", True, {"TERM": "dumb"}, False),
        ("auto", True, {"NO_COLOR": "1"}, False),
        ("auto", True, {"NO_COLOR": ""}, True),
        ("auto", False, {"FORCE_COLOR": "1"}, True),
        ("auto", True, {"NO_COLOR": "1", "FORCE_COLOR": "1"}, False),
        ("always", False, {"NO_COLOR": "1"}, True),
        ("never", True, {"FORCE_COLOR": "1"}, False),
    ],
)
def test_color_follows_the_setting_then_the_environment(
    monkeypatch, setting, is_terminal, environment, colored
):
    with monkeypatch.context() as patch:
        patch.setattr(os, "environ", environment)
        patch.setattr(sys, "stdout", _Output(is_terminal=is_terminal))
        result = use_color(setting=setting)

    assert result is colored
