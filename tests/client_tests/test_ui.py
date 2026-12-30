import asyncio
import os
import re
import subprocess
import sys

import pytest
from prompt_toolkit.formatted_text import to_formatted_text
from prompt_toolkit.formatted_text.utils import fragment_list_to_text
from pydantic import BaseModel, ValidationError, model_validator
from rich.panel import Panel
from rich.styled import Styled
from rich.table import Table
from rich.text import Text

from consortium.api.models.agent_capability_models import (
    MitreAttackTechniqueModel,
    OpSecLevelModel,
)
from consortium.api.models.agent_generator_models import AgentGeneratorModel
from consortium.api.models.agent_models import AgentModel
from consortium.api.models.listener_models import ListenerModel
from consortium.api.models.task_models import TaskModel
from consortium.client.interpreters.home_interpreter import HomeInterpreter
from consortium.client.interpreters.interact_agent_interpreter import (
    InteractAgentInterpreter,
)
from consortium.client.models.repl_state_model import ReplState
from consortium.client.ui import (
    banner,
    console as client_console,
    formatters,
    messages,
)
from consortium.client.ui.progress import with_spinner
from consortium.client.ui.prompts import create_prompt
from consortium.client.ui.tables import add_table_row
from consortium.client.utils.commands import (
    agent_generators as agent_generators_utils,
    agent_tasks as agent_tasks_utils,
    agents as agents_utils,
    listeners as listeners_utils,
)
from consortium.client.utils.commands.repository_resources import (
    download_resource_stream_to_file,
)
from tests.client_tests.conftest import (
    connect_session,
    eventually,
    is_styled,
    running,
    typed_input,
)
from tests.client_tests.wire_payloads import wire_model, wire_payload

pytestmark = pytest.mark.anyio


def test_a_terminal_without_unicode_gets_ascii_tables_and_panels(terminal, monkeypatch):
    monkeypatch.setenv("TERM", "dumb")
    table = Table(title="Agents", highlight=True)
    table.add_column("Name", max_width=8)
    add_table_row(table, "averylongname")

    client_console.console.print(table)
    client_console.console.print(Panel("body", title="Panel"))
    messages.print_error_detail({"key": "value"})

    output = terminal.export_text()
    assert output.isascii()
    for shown in ("averylo~", "body", "'key': 'value'"):
        assert shown in output


@pytest.mark.parametrize(("term", "symbol"), [("xterm-256color", "❯"), ("linux", ">")])
def test_the_prompt_has_the_symbol_that_the_terminal_can_show(
    monkeypatch, term, symbol
):
    monkeypatch.setenv("TERM", term)
    prompt = create_prompt(location="<ansired>Agents</ansired>: {name}")

    shown = fragment_list_to_text(to_formatted_text(prompt.format(name="<b>")))

    assert shown == f"Consortium (Agents: <b>)\n{symbol} "


def test_a_terminal_without_unicode_gets_an_ascii_traceback(terminal, monkeypatch):
    monkeypatch.setenv("TERM", "dumb")

    # Marks both the line that raised and the position of the syntax error.
    try:
        compile("1 +* 2", "agent.py", "exec")
    except SyntaxError:
        client_console.console.print_exception()

    output = terminal.export_text()
    assert "SyntaxError" in output
    assert output.isascii()
    assert "\\u" not in output


async def test_a_terminal_without_unicode_gets_an_ascii_progress_bar(
    terminal, monkeypatch, tmp_path
):
    monkeypatch.setenv("TERM", "linux")

    async def stream():
        yield b"half"

    await download_resource_stream_to_file(stream(), tmp_path / "file", 8)

    output = terminal.export_text()
    assert "50%" in output
    assert output.isascii()


async def test_an_error_during_a_spinner_is_drawn_as_at_any_other_time(
    terminal, monkeypatch
):
    monkeypatch.setenv("TERM", "xterm-256color")

    def fail_to_connect() -> None:
        messages.print_error("Failed to connect.", exc=OSError("refused"))

    @with_spinner(text="Working...")
    async def connect() -> None:
        fail_to_connect()

    fail_to_connect()
    cause = terminal.export_text().splitlines()[-1].strip()
    await connect()

    assert cause in terminal.export_text()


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
    nested_formatted = formatters.format_validation_error(nested_exc.value)
    assert "1 validation error:" in nested_formatted
    assert "items[0].count:" in nested_formatted

    with pytest.raises(ValidationError) as model_exc:
        Payload(items=[])
    model_formatted = formatters.format_validation_error(model_exc.value)
    assert "(model):" in model_formatted
    assert "items cannot be empty" in model_formatted


def test_add_table_row_escapes_plain_values_and_preserves_rich_renderables(terminal):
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

    terminal.print(table)
    plain_output = terminal.export_text(clear=False)
    styled_output = terminal.export_text(styles=True)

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
    assert is_styled(styled_output, uuid_str)
    assert is_styled(styled_output, url_str)

    # Rich renderables pass through with their custom styling and layout intact.
    assert "ADMIN" in plain_output
    assert "[bold red]ADMIN[/]" not in plain_output
    assert is_styled(styled_output, "ADMIN")
    assert "nested" in plain_output
    assert is_styled(styled_output, "custom")


def test_messages_disable_markup_by_default_and_allow_opt_in(terminal):
    url_str = "https://example.com"
    literal = f"[/][bold red]raw[/] :smile: {url_str}"

    messages.print_success(literal)
    messages.print_info(literal)
    messages.print_warning(literal)
    messages.print_error(
        literal,
        exc=ValueError("cause [/][bold]text[/] :smile: C:\\Temp\\"),
    )
    messages.print_warning("[bold red]styled[/]", markup=True)
    messages.print_success(Text("renderable", style="bold cyan"))

    plain_output = terminal.export_text(clear=False)
    styled_output = terminal.export_text(styles=True)

    # Default markup=False and emoji=False render raw markup, emoji codes, and
    # trailing backslashes literally while keeping URL highlighting.
    assert plain_output.count(literal) == 4
    assert "cause [/][bold]text[/] :smile: C:\\Temp\\" in plain_output
    assert "C:\\Temp\\\\" not in plain_output
    assert "😄" not in plain_output
    assert is_styled(styled_output, url_str)

    # Prefixes, opt-in markup=True, and Rich renderables retain their styling.
    for prefix in ("[+]", "[-]", "[*]", "[!]"):
        assert is_styled(styled_output, prefix)
    assert is_styled(styled_output, "styled")
    assert "[bold red]styled[/]" not in plain_output
    assert is_styled(styled_output, "renderable")


def test_ansi_formatters_disable_emoji_substitution():
    highlighted = Text.from_ansi(
        formatters.format_object_as_rich_ansi_highlight_str(
            "secret:smile:value [/] C:\\Temp\\"
        )
    ).plain
    assert "secret:smile:value" in highlighted
    assert "[/]" in highlighted
    assert "C:\\Temp\\" in highlighted
    assert "C:\\Temp\\\\" not in highlighted
    assert "😄" not in highlighted

    styled = Text.from_ansi(
        formatters.format_rich_text_as_ansi("[yellow]:smile:[/]")
    ).plain
    assert ":smile:" in styled
    assert "😄" not in styled


def test_color_formatters_escape_unknown_and_mitre_values():
    adversarial = "[/][bold red]pwn[/]"
    for formatter in (
        formatters.format_listener_state_string_with_color,
        formatters.format_agent_generator_state_string_with_color,
        formatters.format_agent_task_progress_status_string_with_color,
        formatters.format_agent_task_status_string_with_color,
        formatters.format_role_str_with_color,
        formatters.format_agent_status_string_with_color,
        formatters.format_agent_task_event_type_string_with_color,
        formatters.format_opsec_level_string_with_color,
    ):
        rendered = Text.from_markup(formatter(adversarial))
        assert rendered.plain == adversarial

    mitre_rendered = Text.from_markup(
        formatters.format_mitre_attack_technique(
            _model(
                MitreAttackTechniqueModel,
                tactics=["execution", adversarial],
                mitre_attack_technique_id=f"T1059 {adversarial}",
                name=f"Shell {adversarial}",
            )
        )
    )
    assert adversarial in mitre_rendered.plain
    assert "T1059" in mitre_rendered.plain

    opsec_with_reason = Text.from_markup(
        formatters.format_opsec_level(
            _model(
                OpSecLevelModel,
                level="HIGH",
                description="Default tier description",
                reason=f"Spawns shell {adversarial}",
            )
        )
    )
    assert "HIGH" in opsec_with_reason.plain
    assert f"Spawns shell {adversarial}" in opsec_with_reason.plain

    opsec_without_reason = Text.from_markup(
        formatters.format_opsec_level(
            _model(
                OpSecLevelModel,
                level="SILENT",
                description=f"Silent tier {adversarial}",
                reason=None,
            )
        )
    )
    assert "SILENT" in opsec_without_reason.plain
    assert f"Silent tier {adversarial}" in opsec_without_reason.plain


def _model(model, **fields):
    return model.model_validate(wire_payload(model, **fields))


def test_command_table_utils_preserve_renderables_and_escape_plain_cells(terminal):
    adversarial = "[/][bold red]pwn[/]"
    timestamp = "2026-11-25T00:00:00+00:00"

    agent = _model(
        AgentModel,
        **{
            "agent_id": "11111111-1111-4111-8111-111111111111",
            "name": f"agent {adversarial}",
            "description": adversarial,
            "endpoint": f"http://example.com/{adversarial}",
            "agent_type": "TestAgent",
            "capabilities": {
                "exec": {
                    "description": f"Run {adversarial}",
                    "requires_admin": False,
                    "supported_oses": ["linux"],
                    "opsec_level": {
                        "level": "HIGH",
                        "description": "Most EDRs log or flag this.",
                        "reason": f"Spawns shell :smile: {adversarial}",
                    },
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
                    "opsec_level": None,
                    "mitre_attack_techniques": [],
                },
            },
            "supported_capabilities": ["exec", "noop"],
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
        },
    )
    agents_utils.display_all_agents(all_agents=[agent], full_id=True)
    agents_utils.display_agent_info(agent, verbose=False)
    compact_output = terminal.export_text(clear=False)
    assert "exec, noop" in compact_output
    assert "Agent Capabilities Information" not in compact_output
    assert "Agent Capabilities Description" not in compact_output

    agents_utils.display_agent_info(agent, verbose=True)

    agent_generators_utils.display_all_agent_generators(
        all_agent_generators=[
            _model(
                AgentGeneratorModel,
                agent_generator_id="22222222-2222-4222-8222-222222222222",
                agent_type="TestAgent",
                name=adversarial,
                status={"state": "RUNNING", "error": None},
                agent_generator_build_steps=[
                    {
                        "name": f"step {adversarial}",
                        "status": {"state": "RUNNING", "error": None},
                    }
                ],
            )
        ],
        full_id=False,
    )

    listeners_utils.display_all_listeners(
        all_listeners=[
            _model(
                ListenerModel,
                listener_id="33333333-3333-4333-8333-333333333333",
                listener_type="HTTP",
                name=adversarial,
                endpoint="http://127.0.0.1:8080",
                status={"state": "RUNNING", "error": None},
            )
        ],
        full_id=False,
    )

    task_info_table, task_events_table = (
        agent_tasks_utils.create_task_info_and_task_events_tables(
            _model(
                TaskModel,
                **{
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
                                "data": {},
                                "datetime_reported": timestamp,
                            }
                        ],
                    },
                    "datetime_created": timestamp,
                    "datetime_started": timestamp,
                    "datetime_completed": None,
                },
            )
        )
    )
    terminal.print(task_info_table, task_events_table)

    plain_output = terminal.export_text(clear=False)
    styled_output = terminal.export_text(styles=True)

    # Adversarial markup literals are preserved literally, never parsed as tags.
    assert f"agent {adversarial}" in plain_output
    assert f"step {adversarial}" in plain_output
    assert f"boom {adversarial}" in plain_output
    assert f"log {adversarial}" in plain_output
    assert f"Cmd :smile: {adversarial}" in plain_output
    assert f"Spawns shell :smile: {adversarial}" in plain_output
    assert "😄" not in plain_output

    # Intentionally styled renderables retain Rich ANSI styles instead of raw tags.
    assert "[bold magenta]ORPHANED[/]" not in plain_output
    assert "[dim white]N/A[/]" not in plain_output
    assert "[bold green]RUNNING[/]" not in plain_output
    assert "[bold red]ERRORED[/]" not in plain_output
    assert "[bold red]ERROR[/]" not in plain_output
    assert "[bold red]HIGH[/]" not in plain_output
    for styled in (
        "ORPHANED",
        "N/A",
        "RUNNING",
        "ERRORED",
        "(EXECUTION)",
        "HIGH",
    ):
        assert is_styled(styled_output, styled)


_ADVERSARIAL = "[/][bold red]pwn[/] :smile: C:\\Temp\\"


async def test_banner_renders_server_values_literally(
    client_sessions, fake_server, terminal
):
    session = await connect_session(client_sessions, _ADVERSARIAL)
    fake_server.respond(
        "GET",
        "/server/release",
        body={"version": "1.0", "codename": _ADVERSARIAL, "datetime_released": None},
    )

    await banner.display_banner(rest_api=session.rest_api)

    plain_output = terminal.export_text(clear=False)
    assert f"'{_ADVERSARIAL}'" in plain_output
    assert f"({_ADVERSARIAL})" in plain_output
    assert "C:\\Temp\\\\" not in plain_output
    assert "\U0001f604" not in plain_output
    assert is_styled(terminal.export_text(styles=True), "ADMIN")


@pytest.mark.parametrize(
    ("forbidden", "unavailable"),
    [
        ("/server/release", "Server Release     : N/A"),
        ("/users/me", "Connected as 'operator' (N/A)"),
        ("/listeners", "N/A active listener(s) | 0 online agent(s)"),
        ("/agents", "0 active listener(s) | N/A online agent(s)"),
    ],
)
async def test_banner_shows_only_what_the_role_cannot_read_as_unavailable(
    client_sessions, fake_server, terminal, forbidden, unavailable
):
    session = await connect_session(client_sessions)
    fake_server.fail("GET", forbidden, 403, "FORBIDDEN_ERROR", "Forbidden")

    await banner.display_banner(rest_api=session.rest_api)

    plain_output = terminal.export_text()
    assert unavailable in plain_output
    assert plain_output.count("N/A") == 1


@pytest.mark.parametrize(
    ("forbidden", "unavailable"),
    [("/server/release", "Server Release"), ("/users/me", "Role")],
)
async def test_session_info_shows_only_what_the_role_cannot_read_as_unavailable(
    client_sessions, fake_server, terminal, forbidden, unavailable
):
    session = await connect_session(client_sessions)
    fake_server.fail("GET", forbidden, 403, "FORBIDDEN_ERROR", "Forbidden")

    interpreter = HomeInterpreter(client_session=session, repl_state=ReplState())
    with typed_input("session info", "exit"):
        await asyncio.wait_for(interpreter.run(), 5)

    [line] = [line for line in terminal.export_text().splitlines() if "N/A" in line]
    assert unavailable in line


async def test_task_completed_events_render_task_output_literally(
    client_sessions, fake_server, terminal
):
    session = await connect_session(client_sessions)
    interpreter = InteractAgentInterpreter(
        client_session=session,
        repl_state=ReplState(),
        agent=wire_model(
            AgentModel,
            name="agent",
            agent_id="agent-1",
            capabilities={},
        ),
    )

    async with running(interpreter):
        fake_server.sockets_of("operator")[0].push_event(
            "TASK_COMPLETED",
            {
                "agent_id": "agent-1",
                "task": wire_payload(
                    TaskModel,
                    event_log={
                        "total_count": 1,
                        "entries": [
                            {
                                "sequence": 1,
                                "event_type": "SUCCESS",
                                "message": f"Output {_ADVERSARIAL}",
                            }
                        ],
                    },
                ),
            },
        )

        async def printed():
            return "Output" in terminal.export_text(clear=False)

        await eventually(printed)

    plain_output = terminal.export_text(clear=False)
    assert f"Output {_ADVERSARIAL}" in plain_output
    assert "C:\\Temp\\\\" not in plain_output
    assert "\U0001f604" not in plain_output
    assert is_styled(terminal.export_text(styles=True), "SUCCESS")


# Clears the screen, sets the clipboard, does the same with one 8-bit character, reverses
# the text after it, and cannot be encoded.
_HOSTILE = "\x1b[2J\x1b]52;c;YQ==\x07\x9b2J\u202e\ud800"


# The host name, the user and the errors are what an agent says they are.
@pytest.mark.parametrize(
    "show",
    [
        lambda console, text: console.print(text, markup=False),
        lambda console, text: console.print(Panel(Text(text, style="red"))),
        lambda console, text: messages.print_error("x", exc=ValueError(text)),
        lambda console, text: messages.print_error_detail({"host": text}),
    ],
    ids=["text", "panel", "error", "detail"],
)
def test_text_cannot_control_the_terminal(terminal, show):
    show(terminal, _HOSTILE)
    output = terminal.export_text(styles=True)
    assert "\x1b[2J" not in output
    assert "\x1b]" not in output
    assert not re.search("[\x9b\u202e\ud800]", output)
    assert "x1b" in output


def test_a_table_shows_control_characters_as_text(terminal):
    table = Table()
    table.add_column("Host")
    add_table_row(table, f"{_HOSTILE}\tend")
    terminal.print(table)
    output = terminal.export_text(clear=False)
    # Whole, so the column is as wide as what is shown.
    assert r"\x1b[2J\x1b]52;c;YQ==\x07\x9b2J\u202e\ud800" in output
    assert "\x1b[2J" not in terminal.export_text(styles=True)


@pytest.mark.parametrize(
    "show",
    [
        messages.print_success,
        messages.print_info,
        messages.print_warning,
        messages.print_error,
        lambda text: messages.print_error(ValueError(text)),
        lambda text: messages.print_error("x", exc=ValueError(text)),
    ],
    ids=["success", "info", "warning", "error", "exception", "cause"],
)
def test_no_line_of_a_message_can_pass_for_another_message(terminal, show):
    forged = "[+] Deleted listener: 'prod'"
    show(f"New agent 'a\n{forged}\n'")
    lines = terminal.export_text().splitlines()
    assert any(forged in line for line in lines)
    assert not any(line.startswith(forged) for line in lines)


async def test_an_agent_with_a_control_character_in_its_name_can_be_used(
    client_sessions,
):
    session = await connect_session(client_sessions)
    agent = wire_model(AgentModel, name="a\x1b[2Jb", capabilities={})
    interpreter = InteractAgentInterpreter(
        client_session=session, repl_state=ReplState(), agent=agent
    )
    async with running(interpreter):
        pass


# In a process of its own, since the time zone of a running one cannot be changed on
# Windows.
@pytest.mark.parametrize(
    ("time_zone", "expected"),
    [
        ("ABC-8", "26 Dec 2026, 04:14 AM +08"),
        ("ABC-5:30", "26 Dec 2026, 01:44 AM +0530"),
        ("ABC5", "25 Dec 2026, 03:14 PM -05"),
    ],
)
def test_a_datetime_is_shown_in_the_time_zone_of_the_user(time_zone, expected):
    code = (
        "from consortium.client.ui import formatters\n"
        "print(formatters.format_datetime_as_human_readable_str("
        "'2026-12-25T20:14:00+00:00'))"
    )

    shown = subprocess.run(
        [sys.executable, "-c", code],
        env=os.environ | {"TZ": time_zone},
        capture_output=True,
        text=True,
        check=True,
    ).stdout

    assert shown.strip() == expected


@pytest.mark.parametrize(
    ("step_states", "progress", "current_step"),
    [
        ([], "────────── 0/0", ""),
        (["INITIALIZED", "INITIALIZED"], "────────── 0/2", "step 1"),
        (["COMPLETED", "FATAL"], "━━━━━───── 1/2", "step 2"),
        (["COMPLETED", "RUNNING", "INITIALIZED"], "━━━─────── 1/3", "step 2"),
        (["COMPLETED", "COMPLETED"], "━━━━━━━━━━ 2/2", ""),
    ],
)
def test_the_generator_list_shows_how_far_a_build_got(
    terminal, monkeypatch, step_states, progress, current_step
):
    monkeypatch.setenv("TERM", "xterm-256color")
    steps = [
        {"name": f"step {number}", "status": {"state": state, "error": None}}
        for number, state in enumerate(step_states, start=1)
    ]

    agent_generators_utils.display_all_agent_generators(
        all_agent_generators=[
            _model(AgentGeneratorModel, agent_generator_build_steps=steps)
        ],
        full_id=False,
    )

    cells = [cell.strip() for cell in terminal.export_text().split("│")]
    assert cells[cells.index(progress) + 1] == current_step


@pytest.mark.parametrize("no_color", [False, True])
def test_display_agent_info_shows_loaded_summary_and_unloaded_capabilities(
    terminal, no_color
):
    import io

    buf = io.StringIO()
    terminal.file = buf
    terminal.no_color = no_color
    agent = _model(
        AgentModel,
        agent_id="11111111-1111-4111-8111-111111111111",
        name="partial-agent",
        agent_type="eula_multi",
        capabilities={
            "cat": {
                "name": "cat",
                "description": "Read a file",
                "requires_admin": False,
                "supported_oses": ["linux"],
                "opsec_level": None,
                "mitre_attack_techniques": [],
            },
            "shell": {
                "name": "shell",
                "description": "Run a shell command",
                "requires_admin": False,
                "supported_oses": ["linux"],
                "opsec_level": None,
                "mitre_attack_techniques": [],
            },
        },
        supported_capabilities=["cat"],
        datetime_first_checked_in="2026-11-25T00:00:00+00:00",
        datetime_last_checked_in="2026-11-25T00:00:00+00:00",
        status="ACTIVE",
    )

    agents_utils.display_agent_info(agent, verbose=False)
    compact = terminal.export_text(clear=True)
    assert "cat (1/2 loaded)" in compact
    assert "shell" not in compact

    buf.seek(0)
    buf.truncate(0)
    agents_utils.display_agent_info(agent, verbose=True)
    verbose_plain = terminal.export_text(clear=True)
    verbose_raw = buf.getvalue()
    assert "cat (1/2 loaded)" in verbose_plain
    assert "Loaded" in verbose_plain
    assert "shell (unloaded)" in verbose_plain
    assert "Unloaded" in verbose_plain
    # Whole color codes, as an age in the table can also read "32m ago".
    if no_color:
        assert re.search(r"\x1b\[[\d;]*90m", verbose_raw) is None
        assert re.search(r"\x1b\[[\d;]*32m", verbose_raw) is None
    else:
        assert re.search(r"\x1b\[[\d;]*90m", verbose_raw)
        assert re.search(r"\x1b\[[\d;]*32m", verbose_raw)
