"""Renders the model's replies, which are Markdown, for the terminal."""

import io
import re

from prompt_toolkit.formatted_text import ANSI, StyleAndTextTuples, to_formatted_text
from rich.console import Console
from rich.markdown import Heading, Markdown
from rich.theme import Theme

from consortium.harness.ui.terminal import TerminalSupport

_MIN_COLUMNS = 20

# No background of its own, which would show as a box on most colour themes.
_THEME = Theme({"markdown.code": "bold cyan"})

# Control characters other than a tab or newline: some start terminal sequences, and
# prompt_toolkit gives others a meaning of its own.
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")

# The spaces rich fills each line up with, which would wrap in a narrowed terminal.
_PADDING = re.compile(r" +((?:\x1b\[[0-9;]*m)*)$", re.MULTILINE)


# Rich centres top-level headings; without an alignment here they go to the left.
class _LeftHeading(Heading):
    LEVEL_ALIGN = {}


class _ReplyMarkdown(Markdown):
    elements = {**Markdown.elements, "heading_open": _LeftHeading}


def format_reply(
    reply: str, terminal: TerminalSupport, columns: int, indent: str
) -> StyleAndTextTuples:
    """The reply as formatted text, its lines after the first starting with `indent`.

    A terminal without Unicode is shown the Markdown as it is, since rendering it draws
    with symbols such a terminal lacks.
    """
    reply = _CONTROL.sub("?", reply.replace("\r\n", "\n"))
    if not terminal.unicode:
        return [("", reply)]
    markdown = _ReplyMarkdown(
        reply,
        code_theme="ansi_dark",
        # Shows where a link leads, beside its text, instead of hiding it in the text.
        hyperlinks=False,
    )
    _keep_all_text(markdown)
    output = io.StringIO()
    Console(
        file=output,
        force_terminal=True,
        color_system=terminal.colour_system,  # ty: ignore[invalid-argument-type]
        legacy_windows=False,
        width=max(columns - len(indent), _MIN_COLUMNS),
        theme=_THEME,
    ).print(markdown)
    text = _PADDING.sub(r"\1", output.getvalue()).strip("\n")
    return to_formatted_text(ANSI(text.replace("\n", f"\n{indent}")))


# Rich leaves out HTML, which in a reply is more often a placeholder such as <path>, and
# joins lines that a single newline separates, which a model means to be separate.
def _keep_all_text(markdown: Markdown) -> None:
    for block in markdown.parsed:
        if block.type == "html_block":
            block.type = "fence"
        for token in block.children or ():
            if token.type == "html_inline":
                token.type = "text"
            elif token.type == "softbreak":
                token.type = "hardbreak"
