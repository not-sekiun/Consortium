import pytest
from prompt_toolkit.formatted_text import StyleAndTextTuples, fragment_list_to_text

from consortium.harness.ui.reply_view import format_reply
from consortium.harness.ui.terminal import TerminalSupport

_TERMINAL = TerminalSupport(colour_system="truecolor", unicode=True)


def _format(
    reply: str, terminal: TerminalSupport = _TERMINAL, columns: int = 60
) -> StyleAndTextTuples:
    return format_reply(reply=reply, terminal=terminal, columns=columns, indent="  ")


def _shown(reply: str, columns: int = 60) -> str:
    return fragment_list_to_text(_format(reply=reply, columns=columns))


def test_markdown_is_rendered():
    reply = "Some **bold** and `code`.\n\n- one\n- two\n\n```python\nx = 1\n```"
    shown = _shown(reply)

    assert shown.startswith("Some bold and code.\n")
    assert "• one" in shown
    assert "x = 1" in shown
    assert "*" not in shown and "`" not in shown
    styles = {text: style for style, text, *_ in _format("a **b**")}
    assert "bold" in styles["b"] and "bold" not in styles["a"]


def test_headings_are_left_aligned():
    for marks in ("#", "##", "###"):
        assert _shown(f"{marks} Title\n\ntext") == "Title\n  \n  text"


def test_plain_text_and_its_line_breaks_are_kept():
    assert _shown("Roses are red\nViolets are blue\n\nThe end") == (
        "Roses are red\n  Violets are blue\n  \n  The end"
    )


@pytest.mark.parametrize("reply", ["Replace <path> with yours.", "<div>\nhi\n</div>"])
def test_text_in_angle_brackets_is_not_left_out(reply):
    shown = _shown(reply)
    assert all(word in shown for word in reply.split())


def test_a_link_shows_where_it_leads():
    assert _shown("[docs](https://example.com)") == "docs (https://example.com)"


def test_long_lines_are_wrapped_within_the_terminal():
    lines = _shown("word " * 40, columns=30).split("\n")
    assert len(lines) > 1
    assert all(len(line) <= 30 for line in lines)
    assert all(line.startswith("  word") for line in lines[1:])


def test_escape_sequences_in_a_reply_have_no_effect():
    fragments = _format("a \x1b[31mred\x1b[0m \x9b31mb")
    assert fragment_list_to_text(fragments) == "a ?[31mred?[0m ?31mb"
    assert {style for style, *_ in fragments} == {""}


def test_without_colour_or_unicode_the_reply_is_still_readable():
    no_colour = TerminalSupport(colour_system=None, unicode=True)
    assert fragment_list_to_text(_format("# Hi\n\n`x`", no_colour)).split() == [
        "Hi",
        "x",
    ]
    ascii_only = TerminalSupport(colour_system="standard", unicode=False)
    assert _format("- **a**", ascii_only) == [("", "- **a**")]


@pytest.mark.parametrize("unicode", [True, False])
def test_control_characters_are_replaced(unicode):
    # \x01 and \x02 make prompt_toolkit write what is between them as it is.
    terminal = TerminalSupport(colour_system=None, unicode=unicode)
    shown = _format("a\x01\x1b]0;title\x07\x02b\x9bc", terminal=terminal)
    assert fragment_list_to_text(shown) == "a??]0;title??b?c"
    assert "ZeroWidthEscape" not in str(shown)
