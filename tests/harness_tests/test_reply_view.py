import pytest
from prompt_toolkit.formatted_text import StyleAndTextTuples, fragment_list_to_text

from consortium.harness.ui.reply_view import format_reply
from consortium.harness.ui.terminal import TerminalSupport

_TERMINAL = TerminalSupport(colour_system="truecolor", unicode=True)


def _format(
    reply: str, terminal: TerminalSupport = _TERMINAL, columns: int = 60
) -> StyleAndTextTuples:
    return format_reply(reply=reply, terminal=terminal, columns=columns, indent="  ")


def test_escape_sequences_in_a_reply_have_no_effect():
    fragments = _format("a \x1b[31mred\x1b[0m \x9b31mb")
    assert fragment_list_to_text(fragments) == "a ?[31mred?[0m ?31mb"
    assert {style for style, *_ in fragments} == {""}


@pytest.mark.parametrize("unicode", [True, False])
def test_control_characters_are_replaced(unicode):
    # \x01 and \x02 make prompt_toolkit write what is between them as it is.
    terminal = TerminalSupport(colour_system=None, unicode=unicode)
    shown = _format("a\x01\x1b]0;title\x07\x02b\x9bc", terminal=terminal)
    assert fragment_list_to_text(shown) == "a??]0;title??b?c"
    assert "ZeroWidthEscape" not in str(shown)
