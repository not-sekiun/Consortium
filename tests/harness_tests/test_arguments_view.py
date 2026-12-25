from typing import Any

from prompt_toolkit.formatted_text import fragment_list_to_text

from consortium.harness.ui.arguments_view import format_arguments


def _shown(args: dict[str, Any], columns: int = 80) -> list[str]:
    fragments = format_arguments(args=args, columns=columns, gutter="|")
    return fragment_list_to_text(fragments).split("\n")


def test_text_that_would_hide_a_part_of_itself_is_shown_escaped():
    hidden = "rm -rf x\r\x1b[2Kls\u202e\u200b\x08"
    escaped = r'"rm -rf x\r\u001b[2Kls\u202e\u200b\b"'
    assert _shown({"command": hidden}) == [f"  command  {escaped}"]
    assert _shown({"command": [f"{hidden}\nls"]})[2] == f"      | {escaped}"
    # A name is the model's too, and cannot start a line of its own.
    assert _shown({"a\nb": {"c\x1b": 1}}) == [r'  "a\nb"', r'    "c\u001b"  1']


def test_different_values_never_look_the_same():
    pairs = [
        ("abc", "abc\n"),
        ("abc\n", "abc\r\n"),
        ("a\nb", "a\nb\n"),
        ("a\tb", "a    b"),
        ("a\tb", r"a\tb"),
        ("5", '"5"'),
        ("a\n\x1b", "a\n\\u001b"),
        ("a\n\x1b", 'a\n"\\u001b"'),
    ]
    for one, other in pairs:
        assert _shown({"text": one}) != _shown({"text": other})


def test_no_line_is_wider_than_the_terminal():
    # A wider one would be wrapped by the terminal to where only the UI's lines start.
    fake = " " * 90 + "run_shell needs approval: safe"
    nested: Any = "text " * 40
    for _ in range(60):
        nested = {"key": [nested]}
    args = {fake: 1, fake + "2": "a\nb", "command": "rm -rf x", "deep": nested}
    for columns in (40, 80):
        lines = _shown(args, columns=columns)
        assert max(len(line) for line in lines) <= columns
        assert all(line.startswith("  ") for line in lines)
    # A long name does not push the other values aside either.
    assert "  command  rm -rf x" in _shown(args)
    assert _shown({fake: "5"}) != _shown({fake: 5})
