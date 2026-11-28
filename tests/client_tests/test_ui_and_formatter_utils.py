import asyncio

import pytest
from pydantic import BaseModel, ValidationError, model_validator
from rich.console import Console
from rich.panel import Panel
from rich.styled import Styled
from rich.table import Table
from rich.text import Text

import consortium.client.utils.formatter_utils as formatter_utils
import consortium.client.utils.printer_utils as printer_utils
from consortium.client.utils.ui_utils import add_table_row, with_spinner

pytestmark = pytest.mark.anyio


@pytest.fixture(scope="session")
def anyio_backend():
    return "asyncio"


async def test_with_spinner_defaults_to_no_timeout():
    @with_spinner(text="Working...")
    async def work() -> str:
        await asyncio.sleep(0.01)
        return "done"

    assert await work() == "done"


async def test_with_spinner_enforces_explicit_timeout():
    @with_spinner(text="Working...", timeout=0.05)
    async def slow_work() -> str:
        await asyncio.sleep(1)
        return "late"

    with pytest.raises(TimeoutError):
        await slow_work()


def test_format_validation_error_renders_nested_locations_and_model_errors():
    class Item(BaseModel):
        count: int

    class Payload(BaseModel):
        items: list[Item]

        @model_validator(mode="after")
        def _reject_empty(self):
            if not self.items:
                raise ValueError("items cannot be empty")
            return self

    with pytest.raises(ValidationError) as nested_exc:
        Payload(items=[{"count": "bad"}])
    nested_formatted = formatter_utils.format_validation_error(nested_exc.value)
    assert "1 validation error:" in nested_formatted
    assert "items[0].count:" in nested_formatted

    with pytest.raises(ValidationError) as model_exc:
        Payload(items=[])
    model_formatted = formatter_utils.format_validation_error(model_exc.value)
    assert "(model):" in model_formatted
    assert "items cannot be empty" in model_formatted


def test_add_table_row_escapes_plain_values_and_preserves_rich_renderables():
    table = Table(highlight=True)
    table.add_column("Value")
    table.add_column("Styled")
    table.add_column("Nullable")

    uuid_str = "123e4567-e89b-12d3-a456-426614174000"
    url_str = "https://example.com/path"

    add_table_row(
        table,
        f"[/][bold red]literal[/] {url_str}",
        Text.from_markup("[bold red]ADMIN[/]"),
        None,
        end_section=True,
    )
    add_table_row(
        table,
        uuid_str,
        Panel("nested", style="cyan"),
        Styled(Text("custom"), "italic"),
        style="dim",
    )
    add_table_row(table, 42, True, r"\[/]")

    capture = Console(
        record=True, width=160, force_terminal=True, color_system="truecolor"
    )
    capture.print(table)
    plain_output = capture.export_text(clear=False)
    styled_output = capture.export_text(styles=True)

    # Plain values are rendered literally without MarkupError or tag interpretation.
    assert f"[/][bold red]literal[/] {url_str}" in plain_output
    assert r"\[/]" in plain_output
    assert "42" in plain_output
    assert "True" in plain_output

    # Rich highlighting still applies to UUIDs and URLs in escaped plain strings.
    assert f"\x1b[2;93m{uuid_str}\x1b[0m" in styled_output
    assert f"\x1b[4;94m{url_str}\x1b[0m" in styled_output

    # Rich renderables pass through with their custom styling and layout intact.
    assert "ADMIN" in plain_output
    assert "[bold red]ADMIN[/]" not in plain_output
    assert "\x1b[1;31mADMIN" in styled_output
    assert "nested" in plain_output
    assert "\x1b[2;36m" in styled_output
    assert "\x1b[2;3mcustom" in styled_output


def test_printer_utils_disable_markup_by_default_and_allow_opt_in(monkeypatch):
    capture = Console(
        record=True, width=160, force_terminal=True, color_system="truecolor"
    )
    monkeypatch.setattr(printer_utils, "console", capture)

    url_str = "https://example.com"
    literal = f"[/][bold red]raw[/] {url_str}"

    printer_utils.print_success(literal)
    printer_utils.print_info(literal)
    printer_utils.print_warning(literal)
    printer_utils.print_error(literal, exc=ValueError("cause [/][bold]text[/]"))
    printer_utils.print_warning("[bold red]styled[/]", markup=True)
    printer_utils.print_success(Text("renderable", style="bold cyan"))

    plain_output = capture.export_text(clear=False)
    styled_output = capture.export_text(styles=True)

    # Default markup=False renders raw markup literally and keeps URL highlighting.
    assert plain_output.count(literal) == 4
    assert "cause [/][bold]text[/]" in plain_output
    assert f"\x1b[4;94m{url_str}\x1b[0m" in styled_output

    # Prefixes, opt-in markup=True, and Rich renderables retain their styling.
    assert "\x1b[1;32m[+]\x1b[0m" in styled_output
    assert "\x1b[1;31m[-]\x1b[0m" in styled_output
    assert "\x1b[1;34m[*]\x1b[0m" in styled_output
    assert "\x1b[1;33m[!]\x1b[0m" in styled_output
    assert "\x1b[1;31mstyled\x1b[0m" in styled_output
    assert "[bold red]styled[/]" not in plain_output
    assert "\x1b[1;36mrenderable\x1b[0m" in styled_output
