import io
from unittest.mock import Mock

import pytest
from rich.console import Console

from consortium.harness.ui.terminal import ASCII_SYMBOLS, detect_terminal


@pytest.mark.parametrize(
    ("color", "found", "colour_system", "asks_for_theme"),
    [
        (True, "truecolor", "truecolor", True),
        (True, "standard", "standard", False),
        (True, None, "256", True),  # Color was asked for on an unknown terminal
        (False, "truecolor", None, False),
    ],
)
def test_the_terminal_is_asked_for_its_theme_only_to_blend_colors(
    color, found, colour_system, asks_for_theme
):
    query_theme = Mock(return_value=None)

    terminal = detect_terminal(
        color=color,
        unicode=False,
        console=Console(file=io.StringIO(), color_system=found),
        query_theme=query_theme,
    )

    assert terminal.colour_system == colour_system
    assert terminal.symbols is ASCII_SYMBOLS
    assert query_theme.called is asks_for_theme
