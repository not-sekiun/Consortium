from typing import Any

from rich.console import ConsoleRenderable, RichCast
from rich.style import StyleType
from rich.table import Table
from rich.text import Text

from consortium.client.ui.console import console
from consortium.terminal.text import escape_text

# How much of an ID the list tables show unless the user asks for all of it.
_SHORT_ID_LENGTH = 8


def shorten_id(resource_id: object) -> str:
    return str(resource_id)[:_SHORT_ID_LENGTH]


# Never wrapped or cut off: the other columns make room for the ID.
def add_id_column(table: Table) -> None:
    table.add_column("ID", no_wrap=True)


def create_id_cell(resource_id: object, full_id: bool) -> Text:
    shown = str(resource_id) if full_id else shorten_id(resource_id)
    return Text(escape_text(shown), style="repr.uuid")


def _to_literal_table_cell(value: Any, *, highlight: bool) -> Text:
    # Before the table is laid out, so that its columns fit what is shown.
    text = Text(escape_text(str(value)))
    if highlight:
        console.highlighter.highlight(text)
    return text


def add_table_row(
    table: Table,
    *cells: Any,
    style: StyleType | None = None,
    end_section: bool = False,
) -> None:
    # Wrap plain values in literal Text so Rich neither parses markup nor expands
    # emoji shortcodes or doubles trailing backslashes; preserve Rich renderables.
    sanitized_cells = (
        cell
        if cell is None or isinstance(cell, (ConsoleRenderable, RichCast))
        else _to_literal_table_cell(cell, highlight=table.highlight)
        for cell in cells
    )
    table.add_row(*sanitized_cells, style=style, end_section=end_section)
