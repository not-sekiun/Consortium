import asyncio
from io import StringIO
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pydantic import BaseModel, ValidationError, model_validator
from rich.console import Console
from rich.panel import Panel
from rich.styled import Styled
from rich.table import Table
from rich.text import Text

import consortium.client.interpreters.interact_agent_interpreter as interact_agent_module
import consortium.client.utils.agent_command_utils as agent_command_utils
import consortium.client.utils.agent_generator_command_utils as agent_generator_command_utils
import consortium.client.utils.agent_task_command_utils as agent_task_command_utils
import consortium.client.utils.banner_command_utils as banner_command_utils
import consortium.client.utils.formatter_utils as formatter_utils
import consortium.client.utils.listener_command_utils as listener_command_utils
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
    add_table_row(table, "secret:smile:value", "C:\\Temp\\", None)

    capture = Console(
        file=StringIO(),
        record=True,
        width=160,
        height=40,
        force_terminal=True,
        color_system="truecolor",
        legacy_windows=False,
    )
    capture.print(table)
    plain_output = capture.export_text(clear=False)
    styled_output = capture.export_text(styles=True)

    # Plain values are rendered literally without MarkupError, emoji expansion, or
    # duplicated trailing backslashes.
    assert f"[/][bold red]literal[/] {url_str}" in plain_output
    assert r"\[/]" in plain_output
    assert "42" in plain_output
    assert "True" in plain_output
    assert "secret:smile:value" in plain_output
    assert "😄" not in plain_output
    assert "C:\\Temp\\" in plain_output
    assert "C:\\Temp\\\\" not in plain_output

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
        file=StringIO(),
        record=True,
        width=160,
        height=40,
        force_terminal=True,
        color_system="truecolor",
        legacy_windows=False,
    )
    monkeypatch.setattr(printer_utils, "console", capture)

    url_str = "https://example.com"
    literal = f"[/][bold red]raw[/] :smile: {url_str}"

    printer_utils.print_success(literal)
    printer_utils.print_info(literal)
    printer_utils.print_warning(literal)
    printer_utils.print_error(
        literal,
        exc=ValueError("cause [/][bold]text[/] :smile: C:\\Temp\\"),
    )
    printer_utils.print_warning("[bold red]styled[/]", markup=True)
    printer_utils.print_success(Text("renderable", style="bold cyan"))

    plain_output = capture.export_text(clear=False)
    styled_output = capture.export_text(styles=True)

    # Default markup=False and emoji=False render raw markup, emoji codes, and
    # trailing backslashes literally while keeping URL highlighting.
    assert plain_output.count(literal) == 4
    assert "cause [/][bold]text[/] :smile: C:\\Temp\\" in plain_output
    assert "C:\\Temp\\\\" not in plain_output
    assert "😄" not in plain_output
    assert f"\x1b[4;94m{url_str}\x1b[0m" in styled_output

    # Prefixes, opt-in markup=True, and Rich renderables retain their styling.
    assert "\x1b[1;32m[+]\x1b[0m" in styled_output
    assert "\x1b[1;31m[-]\x1b[0m" in styled_output
    assert "\x1b[1;34m[*]\x1b[0m" in styled_output
    assert "\x1b[1;33m[!]\x1b[0m" in styled_output
    assert "\x1b[1;31mstyled\x1b[0m" in styled_output
    assert "[bold red]styled[/]" not in plain_output
    assert "\x1b[1;36mrenderable\x1b[0m" in styled_output


def test_ansi_formatters_disable_emoji_substitution():
    highlighted = formatter_utils.format_object_as_rich_ansi_highlight_str(
        "secret:smile:value [/] C:\\Temp\\"
    )
    assert "secret:smile:value" in highlighted
    assert "[/]" in highlighted
    assert "C:\\Temp\\" in highlighted
    assert "C:\\Temp\\\\" not in highlighted
    assert "😄" not in highlighted

    styled = formatter_utils.format_rich_text_as_ansi("[yellow]:smile:[/]")
    assert ":smile:" in styled
    assert "😄" not in styled


def test_color_formatters_escape_unknown_and_mitre_values():
    adversarial = "[/][bold red]pwn[/]"
    for formatter in (
        formatter_utils.format_listener_state_string_with_color,
        formatter_utils.format_agent_generator_state_string_with_color,
        formatter_utils.format_agent_task_progress_status_string_with_color,
        formatter_utils.format_agent_task_status_string_with_color,
        formatter_utils.format_role_str_with_color,
        formatter_utils.format_agent_status_string_with_color,
        formatter_utils.format_agent_task_event_type_string_with_color,
    ):
        rendered = Text.from_markup(formatter(adversarial))
        assert rendered.plain == adversarial

    mitre_rendered = Text.from_markup(
        formatter_utils.format_mitre_attack_technique(
            {
                "tactics": ["execution", adversarial],
                "mitre_attack_technique_id": f"T1059 {adversarial}",
                "name": f"Shell {adversarial}",
            }
        )
    )
    assert adversarial in mitre_rendered.plain
    assert "T1059" in mitre_rendered.plain


def test_command_table_utils_preserve_renderables_and_escape_plain_cells(monkeypatch):
    capture = Console(
        file=StringIO(),
        record=True,
        width=200,
        height=50,
        force_terminal=True,
        color_system="truecolor",
        legacy_windows=False,
    )
    monkeypatch.setattr(agent_command_utils, "console", capture)
    monkeypatch.setattr(agent_generator_command_utils, "console", capture)
    monkeypatch.setattr(listener_command_utils, "console", capture)

    adversarial = "[/][bold red]pwn[/]"
    timestamp = "2026-11-25T00:00:00+00:00"

    agent = {
        "agent_id": "11111111-1111-4111-8111-111111111111",
        "name": f"agent {adversarial}",
        "description": adversarial,
        "endpoint": f"http://example.com/{adversarial}",
        "agent_type": {
            "name": "TestAgent",
            "agent_capabilities": {
                "exec": {
                    "description": f"Run {adversarial}",
                    "requires_admin": False,
                    "supported_oses": ["linux"],
                    "mitre_attack_techniques": [
                        {
                            "tactics": ["execution"],
                            "mitre_attack_technique_id": "T1059",
                            "name": f"Cmd :smile: {adversarial}",
                        }
                    ],
                },
                "noop": {
                    "description": "No techniques",
                    "requires_admin": False,
                    "supported_oses": ["linux"],
                    "mitre_attack_techniques": [],
                },
            },
        },
        "user": "root",
        "is_admin": True,
        "os": "linux",
        "version": "1",
        "arch": "x64",
        "pid": 123,
        "locale": "en_US",
        "remote_ip": "127.0.0.1",
        "local_ip": "127.0.0.1",
        "hostname": adversarial,
        "datetime_first_checked_in": timestamp,
        "datetime_last_checked_in": timestamp,
        "status": "ORPHANED",
        "connected_listener": None,
        "agent_data": {"note": adversarial},
    }
    agent_command_utils.display_all_agents([agent])
    agent_command_utils.display_agent_info(agent, verbose=True)

    agent_generator_command_utils.display_all_agent_generators(
        [
            {
                "agent_generator_id": "22222222-2222-4222-8222-222222222222",
                "agent_type": {"name": "TestAgent"},
                "name": adversarial,
                "status": {"state": "RUNNING", "error": None},
                "agent_generator_build_steps": [
                    {
                        "name": f"step {adversarial}",
                        "status": {"state": "COMPLETED", "error": None},
                    }
                ],
            }
        ]
    )

    listener_command_utils.display_all_listeners(
        [
            {
                "listener_id": "33333333-3333-4333-8333-333333333333",
                "listener_type": {"name": "HTTP"},
                "name": adversarial,
                "endpoint": "http://127.0.0.1:8080",
                "status": {"state": "RUNNING", "error": None},
            }
        ]
    )

    task_info_table, task_events_table = (
        agent_task_command_utils.create_task_info_and_task_events_tables(
            {
                "task_id": "44444444-4444-4444-8444-444444444444",
                "command": adversarial,
                "arguments": {"arg": adversarial},
                "status": {
                    "state": "ERRORED",
                    "error": {"message": f"boom {adversarial}"},
                },
                "event_log": {
                    "current_progress": None,
                    "total_count": 1,
                    "entries": [
                        {
                            "sequence": 1,
                            "event_type": "ERROR",
                            "message": f"log {adversarial}",
                            "datetime_reported": timestamp,
                        }
                    ],
                },
                "datetime_created": timestamp,
                "datetime_started": timestamp,
                "datetime_completed": None,
            }
        )
    )
    capture.print(task_info_table, task_events_table)

    plain_output = capture.export_text(clear=False)
    styled_output = capture.export_text(styles=True)

    # Adversarial markup literals are preserved literally, never parsed as tags.
    assert f"agent {adversarial}" in plain_output
    assert f"step {adversarial}" in plain_output
    assert f"boom {adversarial}" in plain_output
    assert f"log {adversarial}" in plain_output
    assert f"Cmd :smile: {adversarial}" in plain_output
    assert "😄" not in plain_output

    # Intentionally styled renderables retain Rich ANSI styles instead of raw tags.
    assert "[bold magenta]ORPHANED[/]" not in plain_output
    assert "[dim white]N/A[/]" not in plain_output
    assert "[bold green]COMPLETED[/]" not in plain_output
    assert "[bold green]RUNNING[/]" not in plain_output
    assert "[bold red]ERRORED[/]" not in plain_output
    assert "[bold red]ERROR[/]" not in plain_output
    assert "\x1b[1;35mORPHANED" in styled_output
    assert "\x1b[2;37mN/A" in styled_output
    assert "\x1b[1;32mCOMPLETED" in styled_output
    assert "\x1b[1;32mRUNNING" in styled_output
    assert "\x1b[1;31mERRORED" in styled_output
    assert "\x1b[1;31mERROR" in styled_output
    assert "\x1b[1;34m(EXECUTION)" in styled_output


async def test_banner_and_task_completed_panel_render_markup_literals(monkeypatch):
    adversarial = "[/][bold red]pwn[/] :smile: C:\\Temp\\"
    capture = Console(
        file=StringIO(),
        record=True,
        width=200,
        height=60,
        force_terminal=True,
        color_system="truecolor",
        emoji=False,
        legacy_windows=False,
    )
    monkeypatch.setattr(banner_command_utils, "console", capture)
    monkeypatch.setattr(interact_agent_module, "console", capture)
    monkeypatch.setattr(printer_utils, "console", capture)

    rest_api = SimpleNamespace(
        username=adversarial,
        get_server_release=AsyncMock(
            return_value={"version": "1.0", "codename": adversarial}
        ),
        get_all_listeners=AsyncMock(return_value=[]),
        get_own_user_info=AsyncMock(return_value={"role": {"name": "ADMIN"}}),
        get_all_agents=AsyncMock(return_value=[]),
    )
    await banner_command_utils.display_banner(rest_api=rest_api)

    interpreter = object.__new__(interact_agent_module.InteractAgentInterpreter)
    interpreter.agent = {"agent_id": "agent-1"}
    await interpreter._agent_task_completed_event_handler(
        {
            "message": f"Task done {adversarial}",
            "data": {
                "agent_id": "agent-1",
                "task": {
                    "event_log": {
                        "total_count": 1,
                        "entries": [
                            {
                                "sequence": 1,
                                "event_type": "SUCCESS",
                                "message": f"Output {adversarial}",
                            }
                        ],
                    }
                },
            },
        }
    )

    plain_output = capture.export_text(clear=False)
    styled_output = capture.export_text(styles=True)
    assert f"'{adversarial}'" in plain_output
    assert f"({adversarial})" in plain_output
    assert f"Output {adversarial}" in plain_output
    assert "C:\\Temp\\\\" not in plain_output
    assert "😄" not in plain_output
    assert "\x1b[1;31mADMIN" in styled_output
    assert "\x1b[1;32mSUCCESS" in styled_output
