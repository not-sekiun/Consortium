"""Lays out a tool call's arguments for the person asked to approve it.

It knows nothing about any tool: the layout follows from the values alone, so it suits
whatever a tool takes, objects and lists inside one another included.
"""

import json
from collections.abc import Iterator, Mapping
from typing import Any

from prompt_toolkit.formatted_text import StyleAndTextTuples
from prompt_toolkit.utils import get_cwidth

_INDENT = "  "
# Room for the text where the terminal is narrow or the values are deeply nested.
_MIN_TEXT_WIDTH = 20


def format_arguments(
    args: Mapping[str, Any], columns: int, gutter: str
) -> StyleAndTextTuples:
    """One value per line, and text of several lines as a block under its name.

    The values inside an object or a list are indented under its name. Text that could
    be taken for another kind of value, such as `"5"`, is quoted.

    Nothing is left out, however long, and no two values look the same. A line with
    characters that do not print is quoted, with those escaped; text that ends with a
    newline ends with an empty line. Long lines are wrapped inside their value, so an
    argument cannot pass for something the UI wrote.
    """
    if not args:
        return [("class:hint", f"{_INDENT}No arguments.")]
    lines = _format_items(
        items=[(_line(str(name)), value) for name, value in args.items()],
        indent=_INDENT,
        columns=columns,
        gutter=gutter,
    )
    fragments: StyleAndTextTuples = []
    for line in lines:
        if fragments:
            fragments.append(("", "\n"))
        fragments.extend(line)
    return fragments


# Yields the fragments of each line.
def _format_items(
    items: list[tuple[str, Any]], indent: str, columns: int, gutter: str
) -> Iterator[StyleAndTextTuples]:
    # Only the names with a value beside them are lined up.
    label_width = max(
        (get_cwidth(label) for label, value in items if not _is_block(value)),
        default=0,
    )
    for label, value in items:
        name = ("class:argument", f"{indent}{label}")
        if not _is_block(value):
            margin = len(indent) + label_width + 2
            padding = " " * (label_width - get_cwidth(label) + 2)
            text = _line(value) if isinstance(value, str) else _literal(value)
            first, *rest = _wrap(line=text, width=columns - margin)
            yield [name, ("", f"{padding}{first}")]
            for part in rest:
                yield [("", f"{' ' * margin}{part}")]
            continue
        yield [name]
        inner = indent + _INDENT
        if isinstance(value, str):
            for line in value.split("\n"):
                parts = _wrap(
                    line=_line(line, alone=False), width=columns - len(inner) - 2
                )
                # Only the start of a line is marked, to tell it from a wrapped one.
                for mark, part in zip(_marks(gutter), parts, strict=False):
                    yield [("class:hint", f"{inner}{mark} "), ("", part)]
            continue
        yield from _format_items(
            items=[(_line(str(key)), item) for key, item in value.items()]
            if isinstance(value, Mapping)
            else [("-", item) for item in value],
            indent=inner,
            columns=columns,
            gutter=gutter,
        )


def _marks(gutter: str) -> Iterator[str]:
    yield gutter
    while True:
        yield " "


# Whether a value goes under its name rather than beside it.
def _is_block(value: Any) -> bool:
    if isinstance(value, str):
        return "\n" in value
    return isinstance(value, Mapping | list | tuple) and bool(value)


def _literal(value: Any) -> str:
    return escape_unprintable(json.dumps(value, default=str, ensure_ascii=False))


def _line(text: str, alone: bool = True) -> str:
    """A line of text as it is, or quoted if that could be misread.

    A line of a block is not `alone`: that it is text, and its leading spaces, show.
    """
    if text.isprintable() and not text.startswith('"'):
        if not alone or not _looks_like_another_value(text):
            return text
    return escape_unprintable(json.dumps(text, ensure_ascii=False))


def _looks_like_another_value(text: str) -> bool:
    if text != text.strip() or text in ("", "true", "false", "null", "[]", "{}"):
        return True
    try:
        float(text)
    except ValueError:
        return False
    return True


def escape_unprintable(text: str) -> str:
    return "".join(
        character
        if character.isprintable()
        else character.encode("unicode_escape").decode("ascii")
        for character in text
    )


def _wrap(line: str, width: int) -> list[str]:
    width = max(width, _MIN_TEXT_WIDTH)
    parts, used = [""], 0
    for character in line:
        character_width = get_cwidth(character)
        if used + character_width > width:
            parts.append("")
            used = 0
        parts[-1] += character
        used += character_width
    return parts
