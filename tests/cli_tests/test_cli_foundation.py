import asyncio
import importlib
import io
import json
import pathlib
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from consortium.cli import output
from consortium.cli.context import CLIContext
from consortium.cli.main import run
from consortium.cli.ui import widgets
from consortium.cli.ui.widgets import BrowserItem, BrowserState
from consortium.framework.service_exceptions.database_service_exceptions import (
    PersistentDatabaseUnavailableError,
)
from tests.cli_tests.conftest import write_server_config

PROJECT_ROOT = pathlib.Path(__file__).resolve().parents[2]


def _run_python(code: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-c", code],
        cwd=PROJECT_ROOT,
        capture_output=True,
        text=True,
        timeout=30,
    )


# Run in a fresh interpreter by the subprocess tests, which cannot use the fixture.
_REDIRECT_DATA_DIRECTORY = """
from pathlib import Path
from consortium.server.services import paths_service
data_directory = Path({directory!r})
data_directory.mkdir(exist_ok=True)
paths_service.default_server_data_directory = lambda: data_directory
"""


def test_a_name_that_the_output_cannot_encode_is_spelled_out(tmp_path):
    data_dir = tmp_path / "data"
    (data_dir / "assets").mkdir(parents=True)
    (data_dir / "assets" / "\u4f60\u597d.txt").touch()
    write_server_config(data_dir / "server_config.yaml", tmp_path / "consortium.db")
    result = _run_python(
        code=_REDIRECT_DATA_DIRECTORY.format(directory=str(data_dir))
        + """
import sys
from consortium.cli.main import main

sys.stdout.reconfigure(encoding="ascii")
main(argv=["repo", "list", "assets"])
"""
    )
    assert result.returncode == 0, result.stderr
    assert r"\u4f60\u597d.txt" in result.stdout


def test_bare_command_prints_help(capsys):
    assert run(argv=[]) == output.EXIT_OK
    captured = capsys.readouterr()
    assert "usage: consortium" in captured.out
    for command in (
        "server",
        "client",
        "harness",
        "extension",
        "repo",
        "account",
        "role",
    ):
        assert command in captured.out
    assert captured.err == ""


def test_help_and_noninteractive_imports_are_lazy(tmp_path):
    """Help and non-interactive list commands never pull in heavy server/client/TUI modules."""
    data_dir = tmp_path / "data"
    data_dir.mkdir(exist_ok=True)
    write_server_config(data_dir / "server_config.yaml", tmp_path / "consortium.db")
    result = _run_python(
        code=_REDIRECT_DATA_DIRECTORY.format(directory=str(data_dir))
        + """
import sys
from consortium.cli.main import run

for argv in (
    [],
    ["--help"],
    ["server", "--help"],
    ["client", "--help"],
    ["harness", "--help"],
    ["extension", "--help"],
    ["repo", "--help"],
    ["account", "--help"],
    ["role", "--help"],
    ["extension", "list", "--json"],
):
    try:
        code = run(argv=argv)
    except SystemExit as error:
        code = error.code
    assert code == 0, argv
for forbidden in (
    "consortium.server.start_server",
    "consortium.client.start_client",
    "consortium.harness.start_harness",
    "consortium.server.server_services",
    "consortium.cli.ui.widgets",
    "prompt_toolkit",
    "sqlalchemy.ext.asyncio",
):
    assert forbidden not in sys.modules, forbidden

assert run(argv=["repo", "list", "--json"]) == 0
for forbidden in (
    "consortium.server.start_server",
    "consortium.client.start_client",
    "consortium.cli.ui.widgets",
    "consortium.cli.ui.extension_browser",
    "consortium.cli.ui.repo_browser",
    "consortium.cli.ui.account_browser",
    "prompt_toolkit",
):
    assert forbidden not in sys.modules, forbidden
assert not any(name.startswith("consortium.client") for name in sys.modules)
assert not any(name.startswith("consortium.harness") for name in sys.modules)
"""
    )
    assert result.returncode == 0, result.stderr
    assert "usage: consortium" in result.stdout


@pytest.fixture
def entry_point(monkeypatch):
    """Replaces the lazily imported `start_server`/`start_client` modules with fakes.

    Running the real server or client is out of scope here; what the CLI owns is
    parsing their flags and handing them over.
    """

    def install(command: str) -> Mock:
        handler = Mock(return_value=output.EXIT_OK)
        package = importlib.import_module(f"consortium.{command}")
        module = SimpleNamespace(main=handler, sync_extension_dependencies=Mock())
        monkeypatch.setattr(package, f"start_{command}", module, raising=False)
        monkeypatch.setitem(
            sys.modules, f"consortium.{command}.start_{command}", module
        )
        return handler

    return install


@pytest.mark.parametrize(
    ("command", "flags", "expected"),
    [
        (
            "server",
            [],
            {
                "server_config": None,
                "reload": False,
            },
        ),
        (
            "server",
            ["-s", "server.yaml", "-d", "-r"],
            {
                "server_config": "server.yaml",
                "logging.level": "DEBUG",
                "reload": True,
            },
        ),
        (
            "server",
            [
                "--server-config",
                "server.yaml",
                "--debug",
                "--reload",
            ],
            {
                "server_config": "server.yaml",
                "logging.level": "DEBUG",
                "reload": True,
            },
        ),
        (
            "server",
            ["-s"],
            {
                "server_config": None,
                "reload": False,
            },
        ),
        ("client", [], {"client_config": None}),
        (
            "client",
            ["-c", "client.yaml", "-d"],
            {"client_config": "client.yaml", "logging.level": "DEBUG"},
        ),
        (
            "client",
            ["--client-config", "client.yaml", "--debug"],
            {"client_config": "client.yaml", "logging.level": "DEBUG"},
        ),
        ("client", ["-c"], {"client_config": None}),
    ],
)
def test_flags_and_lazy_dispatch(command, flags, expected, entry_point):
    handler = entry_point(command)
    assert run(argv=[command, *flags]) == output.EXIT_OK
    handler.assert_called_once()
    arguments = handler.call_args.kwargs["arguments"]
    assert arguments.command == command
    assert {key: getattr(arguments, key) for key in expected} == expected


def test_keyboard_interrupt_returns_cancelled(entry_point):
    entry_point("server").side_effect = KeyboardInterrupt
    assert run(argv=["server"]) == output.EXIT_CANCELLED


# LangChain is imported as the harness module loads; LangGraph only once the interactive
# UI starts.
@pytest.mark.parametrize(
    ("missing", "argv"),
    [("langchain", ["harness", "-p", "hello"]), ("langgraph", ["harness"])],
)
def test_harness_without_its_dependencies_is_a_clean_error(
    missing, argv, monkeypatch, capsys
):
    # As if the optional `harness` dependency group were not installed.
    harness_package = importlib.import_module("consortium.harness")
    monkeypatch.setitem(sys.modules, missing, None)
    for name in list(sys.modules):
        if name.startswith(f"{missing}."):
            monkeypatch.setitem(sys.modules, name, None)
        elif name.startswith("consortium.harness."):
            monkeypatch.delitem(sys.modules, name)
            monkeypatch.delattr(harness_package, name.rpartition(".")[2], raising=False)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True, raising=False)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True, raising=False)

    assert run(argv=argv) == output.EXIT_ERROR
    error = " ".join(capsys.readouterr().err.split())
    assert missing in error
    assert "--group harness" in error


def test_entry_points_match():
    results = [
        subprocess.run(
            [sys.executable, *arguments, "--help"],
            cwd=PROJECT_ROOT,
            capture_output=True,
            text=True,
            timeout=30,
        )
        for arguments in (["consortium.py"], ["-m", "consortium"])
    ]
    for result in results:
        assert result.returncode == 0, result.stderr
        assert "usage: consortium" in result.stdout
        assert result.stderr == ""
    assert results[0].stdout == results[1].stdout


def test_root_invalid_json_flag_does_not_emit_json_envelope(capsys):
    code = run(argv=["--json"])
    captured = capsys.readouterr()
    assert code == output.EXIT_USAGE
    assert captured.out == ""
    assert "--json" in captured.err


@pytest.mark.parametrize("group", ["extension", "repo", "account"])
@pytest.mark.parametrize("flag", ["--json", "--verbose"])
def test_browse_rejects_direct_command_flags_in_plain_text(group, flag, capsys):
    # Browsers draw a full-screen UI that log lines or a JSON envelope would corrupt.
    code = run(argv=[group, "browse", flag])
    captured = capsys.readouterr()
    assert code == output.EXIT_USAGE
    assert captured.out == ""
    assert flag in captured.err


def test_direct_commands_report_usage_errors_in_their_json_envelope(capsys):
    code = run(argv=["account", "list", "--json", "--bogus"])
    captured = capsys.readouterr()
    assert code == output.EXIT_USAGE
    envelope = json.loads(captured.out)
    assert envelope["ok"] is False
    assert "--bogus" in envelope["errors"][0]["message"]


@pytest.mark.parametrize("group", ["extension", "repo"])
def test_direct_commands_accept_verbose(group, server_data_directory, capsys):
    if group == "repo":
        write_server_config(
            server_data_directory / "server_config.yaml",
            server_data_directory.parent / "consortium.db",
        )
    assert run(argv=[group, "list", "--json", "--verbose"]) == output.EXIT_OK
    assert json.loads(capsys.readouterr().out)["ok"] is True


@pytest.mark.parametrize(
    ("config", "flags", "env_database", "expected"),
    [
        # A missing default configuration file means defaults, which have no database.
        (None, [], False, output.EXIT_ERROR),
        # ... but the environment can still supply one.
        (None, [], True, output.EXIT_OK),
        ("default", [], False, output.EXIT_OK),
        ("explicit", ["--server-config", "{explicit}"], False, output.EXIT_OK),
        # A configuration file the user named must exist.
        (None, ["--server-config", "{explicit}"], False, output.EXIT_USAGE),
    ],
)
def test_account_commands_load_the_server_config_like_the_server(
    config, flags, env_database, expected, server_data_directory, monkeypatch, capsys
):
    database_file = server_data_directory.parent / "consortium.db"
    explicit = server_data_directory.parent / "custom.json"
    if config == "default":
        write_server_config(server_data_directory / "server_config.yaml", database_file)
    elif config == "explicit":
        write_server_config(explicit, database_file)
    if env_database:
        monkeypatch.setenv(
            "CONSORTIUM_DATABASE_URL", f"sqlite+aiosqlite:///{database_file.as_posix()}"
        )

    argv = ["account", "list", "--json", *(f.format(explicit=explicit) for f in flags)]
    code = run(argv=argv)
    envelope = json.loads(capsys.readouterr().out)

    assert code == expected, envelope
    assert envelope["ok"] is (expected == output.EXIT_OK)
    if expected == output.EXIT_OK:
        assert envelope["result"] == []
        assert database_file.exists()


def test_context_opens_the_database_strictly_and_stops_it_on_close(
    server_data_directory,
):
    config = server_data_directory / "server_config.yaml"

    async def exercise():
        write_server_config(config, None)
        async with CLIContext(server_config_path=config) as context:
            with pytest.raises(PersistentDatabaseUnavailableError):
                await context.open_database()
            assert not context.get_server_services().database_service.is_started

        write_server_config(config, server_data_directory / "consortium.db")
        async with CLIContext(server_config_path=config) as context:
            services = await context.open_database()
            assert services.database_service.is_started
            roles = await services.authorization_service.get_all_roles()
            assert {role.name for role in roles} == {"ADMIN", "OPERATOR", "SPECTATOR"}
        assert not services.database_service.is_started

    asyncio.run(exercise())


@pytest.mark.parametrize("verbose", [False, True])
def test_command_logging_is_quiet_unless_verbose(tmp_path, verbose):
    # `account list` with no database configured fails inside a service, which logs the
    # error. Only --verbose may show it, and never on stdout.
    result = _run_python(
        code=_REDIRECT_DATA_DIRECTORY.format(directory=str(tmp_path / "data"))
        + f"""
import os
from loguru import logger
from consortium.cli.main import run

os.environ.pop("CONSORTIUM_DATABASE_URL", None)
argv = ["account", "list", "--json"] + (["--verbose"] if {verbose!r} else [])
assert run(argv=argv) == 1
logger.error("after-command-marker")
"""
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["ok"] is False
    assert ("PersistentDatabaseUnavailableError" in result.stderr) is verbose
    # Service startup chatter stays out, and the command's sinks are gone afterwards.
    assert "Started " not in result.stderr
    assert "after-command-marker" not in result.stderr
    if not verbose:
        assert result.stderr == ""


def test_verbose_tracebacks_show_neither_variables_nor_raw_text(
    server_data_directory, capsys
):
    from loguru import logger

    def create_account(password):
        raise OSError("connection refused\x1b[2J")

    password = "hunter2"
    with CLIContext(verbose=True) as context:
        context.get_server_services()
        try:
            create_account(password)
        except OSError:
            logger.exception("Failed to create the account")

    stderr = capsys.readouterr().err
    assert "create_account(password)" in stderr
    assert "hunter2" not in stderr
    assert "connection refused" in stderr
    assert "\x1b[2J" not in stderr


@pytest.mark.parametrize(
    "show",
    [output.print_error, output.print_warning, output.print_note, output.print_success],
)
def test_no_line_of_a_message_can_pass_for_another_message(capsys, show):
    show("No entry 'a\x1b[2J\nError: forged'")
    captured = capsys.readouterr()
    shown = captured.out + captured.err
    assert r"a\x1b[2J" in shown
    assert "Error: forged" in shown
    assert "Error: forged'" not in shown.splitlines()


@pytest.mark.parametrize("ok", [False, True])
def test_json_envelope(ok, capsys):
    result = {"text": "[red]plain[/red]", "values": [1, 2]}
    errors = [{"message": "failed"}] if not ok else []
    expected = {"ok": ok, "result": result, "errors": errors}
    assert output.build_json_envelope(ok=ok, result=result, errors=errors) == expected
    output.emit_json(ok=ok, result=result, errors=errors)
    captured = capsys.readouterr()
    assert json.loads(captured.out) == expected
    assert "\x1b" not in captured.out
    assert captured.err == ""
    stream = io.StringIO()
    output.emit_json(ok=ok, stream=stream)
    assert json.loads(stream.getvalue()) == {"ok": ok, "result": None, "errors": []}


def test_human_output_routes_and_preserves_literal_text(capsys):
    output.print_error(message="[red]error")
    output.print_warning(message="[yellow]warning")
    output.print_success(message="[green]success")
    captured = capsys.readouterr()
    assert "[green]success" in captured.out
    assert "[red]error" in captured.err
    assert "[yellow]warning" in captured.err
    assert "success" not in captured.err


@pytest.mark.parametrize(
    ("index", "offset", "visible", "expected"),
    [
        (0, 0, 15, 0),
        (2, 5, 3, 2),
        (7, 2, 3, 5),
        (4, 2, 3, 2),
        (5, 2, 3, 3),
        (4, 0, 1, 4),
        (0, 0, 0, 0),
        (-1, -2, -1, 0),
    ],
)
def test_clamp_scroll_offset(index, offset, visible, expected):
    assert (
        widgets.clamp_scroll_offset(index=index, offset=offset, visible=visible)
        == expected
    )


@pytest.mark.parametrize(
    ("stdin_tty", "stdout_tty"),
    [(False, False), (False, True), (True, False), (True, True)],
)
def test_interactive_tty_requirement(stdin_tty, stdout_tty, monkeypatch):
    monkeypatch.setenv("TERM", "xterm")
    monkeypatch.setattr(sys.stdin, "isatty", lambda: stdin_tty)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: stdout_tty)
    assert widgets.is_interactive_tty() is (stdin_tty and stdout_tty)
    if stdin_tty and stdout_tty:
        widgets.require_interactive_tty(
            direct_command_hint="Use consortium server --help."
        )
    else:
        with pytest.raises(
            output.CLIUsageError, match="Use consortium server --help"
        ) as error:
            widgets.require_interactive_tty(
                direct_command_hint="Use consortium server --help."
            )
        assert error.value.exit_code == output.EXIT_USAGE


def test_browser_filter_search_and_state():
    items = [
        BrowserItem(id="a", label="Alpha", category="agents"),
        BrowserItem(id="b", label="BETA", category="plugins"),
        BrowserItem(id="c", label="Alphabet", category="plugins"),
    ]
    state = BrowserState(
        cursor_id="c", selected_ids={"a", "c", "removed"}, search="ALPHA"
    )
    assert [item.id for item in state.reconcile(items=items)] == ["a", "c"]
    assert state.cursor_id == "c"
    assert state.selected_ids == {"a", "c"}
    state.category = "plugins"
    assert state.filtered_items(items=items) == [items[2]]
    assert state.reconcile(items=list(reversed(items))) == [items[2]]
    assert state.cursor_id == "c"
    state.search = "missing"
    assert state.reconcile(items=items) == []
    assert state.cursor_id is None
    assert state.offset == 0
    assert state.selected_ids == {"a", "c"}
    state.search = ""
    state.reconcile(items=items[:2])
    assert state.cursor_id == "b"
    assert state.selected_ids == {"a"}


@pytest.mark.parametrize(
    (
        "keys",
        "expected_action",
        "expected_cursor",
        "expected_selected",
        "expected_category",
    ),
    [
        ("\x1b[B \r", "open", "b", {"b"}, None),
        ("\ta", "actions", "a", set(), "agents"),
        ("r", "refresh", "a", set(), None),
        ("\x03", "cancel", "a", set(), None),
        ("\x1b", "back", "a", set(), None),
    ],
)
def test_browser_keys(
    keys,
    expected_action,
    expected_cursor,
    expected_selected,
    expected_category,
    monkeypatch,
):
    from prompt_toolkit.application import create_app_session
    from prompt_toolkit.input import create_pipe_input
    from prompt_toolkit.output import DummyOutput

    monkeypatch.setattr(widgets, "is_interactive_tty", lambda: True)
    items = [
        BrowserItem(id="a", label="Alpha", category="agents"),
        BrowserItem(id="b", label="Beta", category="plugins"),
    ]
    state = BrowserState()
    with (
        create_pipe_input() as pipe,
        create_app_session(input=pipe, output=DummyOutput()),
    ):
        pipe.send_text(keys)
        action, _item_id = widgets.run_list_browser(
            message="Browse", items=items, state=state
        )
    assert action == expected_action
    assert state.cursor_id == expected_cursor
    assert state.selected_ids == expected_selected
    assert state.category == expected_category


def test_password_is_masked_and_confirmation_retries(monkeypatch):
    monkeypatch.setattr(widgets, "is_interactive_tty", lambda: True)
    session = Mock()
    session.prompt.side_effect = ["secret", "different", "secret", "secret"]
    factory = Mock(return_value=session)
    monkeypatch.setattr(widgets, "PromptSession", factory)
    diagnostic = Mock()
    monkeypatch.setattr(widgets, "print_error", diagnostic)
    assert (
        widgets.prompt_password(message="Password", confirm_password=True) == "secret"
    )
    factory.assert_called_once_with(is_password=True)
    diagnostic.assert_called_once_with(message="Passwords do not match. Try again.")
