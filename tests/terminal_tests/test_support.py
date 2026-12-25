import io
import os
import sys

import pytest

from consortium.terminal.support import supports_unicode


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
        result = supports_unicode()

    assert result is supported
