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
    assert fragment_list_to_text(fragments) == r"a \x1b[31mred\x1b[0m \x9b31mb"
    assert {style for style, *_ in fragments} == {""}


@pytest.mark.parametrize("unicode", [True, False])
def test_control_characters_are_shown_as_text(unicode):
    # \x01 and \x02 make prompt_toolkit write what is between them as it is.
    terminal = TerminalSupport(colour_system=None, unicode=unicode)
    shown = _format("a\x01\x1b]0;title\x07\x02b\x9bc\u202e\r\nd", terminal=terminal)
    lines = [line.strip() for line in fragment_list_to_text(shown).splitlines()]
    assert lines == [r"a\x01\x1b]0;title\x07\x02b\x9bc\u202e", "d"]
    assert "ZeroWidthEscape" not in str(shown)


def test_long_words_in_a_table_are_wrapped_instead_of_cut():
    digest = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
    shown = fragment_list_to_text(
        _format(f"| a | b |\n|---|---|\n| {digest} | {digest} |", columns=40)
    )
    column = "".join(line.split()[0] for line in shown.splitlines()[2:] if line.split())
    assert digest in column
    assert "\u2026" not in shown
