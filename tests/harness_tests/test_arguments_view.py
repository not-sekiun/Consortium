from typing import Any

from prompt_toolkit.formatted_text import fragment_list_to_text

from consortium.harness.ui.arguments_view import format_arguments


def _shown(args: dict[str, Any], columns: int = 80) -> list[str]:
    fragments = format_arguments(args=args, columns=columns, gutter="|")
    return fragment_list_to_text(fragments).split("\n")


def test_short_values_are_lined_up_and_long_text_is_a_block():
    assert _shown({"path": "poem.txt", "limit": 5, "content": "One\n\n  Two"}) == [
        "  path   poem.txt",
        "  limit  5",
        "  content",
        "    | One",
        "    | ",
        "    |   Two",
    ]


def test_objects_and_lists_are_laid_out_the_same_way_at_every_level():
    args = {
        "query": {"tags": ["a", "b"], "limit": 5},
        "files": [{"path": "a.py", "text": "x = 1\ny = 2"}, []],
        "options": {},
    }
    assert _shown(args) == [
        "  query",
        "    tags",
        "      -  a",
        "      -  b",
        "    limit  5",
        "  files",
        "    -",
        "      path  a.py",
        "      text",
        "        | x = 1",
        "        | y = 2",
        "    -  []",
        "  options  {}",
    ]
    assert _shown({}) == ["  No arguments."]


def test_text_that_looks_like_another_value_is_quoted():
    args = {"a": "5", "b": 5, "c": "null", "d": None, "e": "", "f": " x", "g": True}
    assert _shown(args) == [
        '  a  "5"',
        "  b  5",
        '  c  "null"',
        "  d  null",
        '  e  ""',
        '  f  " x"',
        "  g  true",
    ]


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


def test_long_lines_wrap_inside_their_value_and_nothing_is_left_out():
    text = "".join(f"{number:04}" for number in range(100)) + "x"

    beside_its_name = _shown({"command": text}, columns=40)
    assert all(len(line) <= 40 for line in beside_its_name)
    assert beside_its_name[0].startswith("  command  ")
    assert all(line.startswith(" " * 11) for line in beside_its_name[1:])
    assert "".join(line[11:] for line in beside_its_name) == text

    block = _shown({"command": f"first\n{text}"}, columns=40)[1:]
    assert all(len(line) <= 40 for line in block)
    assert "".join(line[6:] for line in block) == f"first{text}"
    # Only the start of a line of the text is marked.
    marked = [line for line in block if line.startswith("    | ")]
    assert marked == ["    | first", block[1]]
    assert all(line.startswith("      ") for line in block[2:])


def test_wide_characters_are_wrapped_by_the_columns_they_take():
    lines = _shown({"content": "a\n" + "\u8a9e" * 40}, columns=46)
    assert [line.count("\u8a9e") for line in lines[2:]] == [20, 20]
