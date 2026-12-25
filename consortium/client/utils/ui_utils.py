import asyncio
import math
from contextlib import suppress
from functools import wraps
from typing import Any

from prompt_toolkit import PromptSession
from prompt_toolkit.formatted_text import AnyFormattedText
from prompt_toolkit.patch_stdout import patch_stdout
from rich.console import ConsoleRenderable, RichCast
from rich.live import Live
from rich.spinner import Spinner
from rich.style import StyleType
from rich.table import Table
from rich.text import Text

from consortium.client.utils.printer_utils import console
from consortium.terminal.support import supports_unicode
from consortium.terminal.text import escape_text

# How much of an ID the list tables show unless the user asks for all of it.
_SHORT_ID_LENGTH = 8


def shorten_id(resource_id: object) -> str:
    return str(resource_id)[:_SHORT_ID_LENGTH]


# Never wrapped or cut off: the other columns make room for the ID.
def add_id_column(table: Table, name: str) -> None:
    table.add_column(name, no_wrap=True)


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


async def confirm_yes_no(prompt: AnyFormattedText) -> bool:
    # Let CancelledError propagate so task or session cancellation is not swallowed.
    try:
        with patch_stdout(raw=True):
            response = await PromptSession().prompt_async(message=prompt)
    except KeyboardInterrupt, EOFError:
        return False
    return response.strip().lower() in ("y", "yes")


# Currently only used for client session connection related functions.
def with_spinner(
    text: str = "Connecting to server...",
    timeout: float | None = None,
):
    def decorator(func):
        @wraps(func)
        async def wrapper(*args, **kwargs):
            spinner_name = "dots" if supports_unicode() else "line"
            if timeout is None:
                spinner = Spinner(spinner_name, text=text)
                with Live(
                    spinner, refresh_per_second=10, transient=True, console=console
                ):
                    return await func(*args, **kwargs)

            initial_remaining = max(0, math.ceil(timeout))
            spinner = Spinner(spinner_name, text=f"{text} ({initial_remaining}s)")

            async def countdown(live: Live) -> None:
                for remaining in range(initial_remaining, 0, -1):
                    spinner.update(text=f"{text} ({remaining}s)")
                    live.update(spinner)
                    await asyncio.sleep(1)

            with Live(
                spinner, refresh_per_second=10, transient=True, console=console
            ) as live:
                countdown_task = asyncio.create_task(countdown(live))
                try:
                    async with asyncio.timeout(timeout):
                        return await func(*args, **kwargs)
                finally:
                    countdown_task.cancel()
                    with suppress(asyncio.CancelledError):
                        await countdown_task

        return wrapper

    return decorator
