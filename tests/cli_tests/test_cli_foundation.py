import argparse
import asyncio
import importlib
import io
import json
import os
import pathlib
import re
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from consortium.cli import output
from consortium.cli.context import CLIContext
from consortium.cli.main import main, run
from consortium.cli.ui import widgets
from consortium.cli.ui.widgets import BrowserItem, BrowserState
from consortium.server.server_reloader import _build_server_subprocess_arguments

PROJECT_ROOT = pathlib.Path(__file__).resolve().parents[2]


def _run_python(code: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-c", code],
        cwd=PROJECT_ROOT,
        capture_output=True,
        text=True,
        timeout=30,
    )


def test_bare_command_prints_help(capsys):
    assert run(argv=[]) == output.EXIT_OK
    captured = capsys.readouterr()
    assert "usage: consortium" in captured.out
    assert "{server,client,component,repo,account,role}" in captured.out
    assert captured.err == ""


@pytest.mark.parametrize(
    "argv",
    [
        [],
        ["--help"],
        ["server", "--help"],
        ["client", "--help"],
        ["repo", "--help"],
        ["account", "--help"],
        ["role", "--help"],
    ],
)
def test_help_imports_are_lazy(argv):
    result = _run_python(
        code=f"""
import sys
from consortium.cli.main import run
try:
    code = run(argv={argv!r})
except SystemExit as error:
    code = error.code
assert code == 0
for name in (
    'consortium.server.start_server',
    'consortium.client.start_client',
    'consortium.server.server_services',
    'consortium.cli.ui.widgets',
):
    assert name not in sys.modules, name
assert not any(name.startswith('consortium.client') for name in sys.modules)
"""
    )
    assert result.returncode == 0, result.stderr
    assert "usage: consortium" in result.stdout


@pytest.mark.parametrize(
    "argv", [["--help"], ["server", "--help"], ["client", "--help"]]
)
def test_help_exits_successfully(argv, capsys):
    with pytest.raises(SystemExit) as error:
        run(argv=argv)
    assert error.value.code == 0
    assert "usage: consortium" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("command", "flags", "expected"),
    [
        (
            "server",
            [],
            {
                "server_config": None,
                "logging_config": None,
                "debug": False,
                "reload": False,
            },
        ),
        (
            "server",
            ["-s", "server.json", "-l", "logging.json", "-d", "-r"],
            {
                "server_config": "server.json",
                "logging_config": "logging.json",
                "debug": True,
                "reload": True,
            },
        ),
        (
            "server",
            [
                "--server-config",
                "server.json",
                "--logging-config",
                "logging.json",
                "--debug",
                "--reload",
            ],
            {
                "server_config": "server.json",
                "logging_config": "logging.json",
                "debug": True,
                "reload": True,
            },
        ),
        (
            "server",
            ["-s", "-l"],
            {
                "server_config": None,
                "logging_config": None,
                "debug": False,
                "reload": False,
            },
        ),
        ("client", [], {"client_config": None, "logging_config": None, "debug": False}),
        (
            "client",
            ["-c", "client.json", "-l", "logging.json", "-d"],
            {
                "client_config": "client.json",
                "logging_config": "logging.json",
                "debug": True,
            },
        ),
        (
            "client",
            [
                "--client-config",
                "client.json",
                "--logging-config",
                "logging.json",
                "--debug",
            ],
            {
                "client_config": "client.json",
                "logging_config": "logging.json",
                "debug": True,
            },
        ),
        (
            "client",
            ["-c", "-l"],
            {"client_config": None, "logging_config": None, "debug": False},
        ),
    ],
)
def test_flags_and_lazy_dispatch(command, flags, expected, monkeypatch):
    handler = Mock()
    package = importlib.import_module(f"consortium.{command}")
    module = SimpleNamespace(main=handler)
    monkeypatch.setattr(package, f"start_{command}", module, raising=False)
    monkeypatch.setitem(sys.modules, f"consortium.{command}.start_{command}", module)
    assert run(argv=[command, *flags]) == output.EXIT_OK
    handler.assert_called_once()
    arguments = handler.call_args.kwargs["arguments"]
    assert arguments.command == command
    assert {key: getattr(arguments, key) for key in expected} == expected


def test_keyboard_interrupt_returns_cancelled(monkeypatch):
    monkeypatch.setattr(
        argparse.ArgumentParser, "parse_args", Mock(side_effect=KeyboardInterrupt)
    )
    assert run(argv=[]) == output.EXIT_CANCELLED


def test_main_exits_with_run_result(monkeypatch):
    module = importlib.import_module("consortium.cli.main")
    mocked_run = Mock(return_value=output.EXIT_CANCELLED)
    monkeypatch.setattr(module, "run", mocked_run)
    with pytest.raises(SystemExit) as error:
        main(argv=[])
    assert error.value.code == output.EXIT_CANCELLED
    mocked_run.assert_called_once_with(argv=[])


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


@pytest.mark.parametrize(
    "entry_point", ["consortium.py", r"C:\Project With Spaces\consortium\__main__.py"]
)
@pytest.mark.parametrize("reload_flag", ["-r", "--reload"])
def test_reloader_arguments(entry_point, reload_flag):
    executable = r"C:\Program Files\Python 3.14\python.exe"
    assert _build_server_subprocess_arguments(
        executable=executable,
        argv=[
            entry_point,
            "server",
            "-s",
            "config with spaces.json",
            reload_flag,
            "-l",
            "logging.json",
            "-d",
        ],
    ) == [
        executable,
        "-m",
        "consortium",
        "server",
        "-s",
        "config with spaces.json",
        "-l",
        "logging.json",
        "-d",
    ]


def test_reloader_strips_both_flags():
    assert _build_server_subprocess_arguments(
        executable="python",
        argv=["consortium.py", "server", "-r", "--reload"],
    ) == ["python", "-m", "consortium", "server"]


def test_reloader_delimiter_works_without_tty(monkeypatch):
    from consortium.server import server_reloader

    printed = []
    monkeypatch.setattr(
        server_reloader,
        "print_formatted_text",
        lambda value: printed.append(str(value)),
    )
    monkeypatch.setattr(
        server_reloader.shutil,
        "get_terminal_size",
        lambda fallback=(80, 24): os.terminal_size(fallback),
    )
    server_reloader._print_delimiter_text("reloading")
    assert printed


def test_root_invalid_json_flag_does_not_emit_json_envelope(capsys):
    code = run(argv=["--json"])
    captured = capsys.readouterr()
    assert code == 2
    assert captured.out == ""
    assert "unrecognized arguments: --json" in captured.err


def test_json_errors_only_for_subcommands_that_define_json(capsys):
    code = run(argv=["account", "browse", "--json"])
    captured = capsys.readouterr()
    assert code == 2
    assert captured.out == ""
    assert "unrecognized arguments: --json" in captured.err

    code = run(argv=["account", "list", "--json", "--bogus"])
    captured = capsys.readouterr()
    assert code == 2
    assert json.loads(captured.out)["errors"] == [
        {"message": "unrecognized arguments: --bogus"}
    ]


def test_paths_service_is_lazy_and_does_not_validate():
    result = _run_python(
        code="""
import sys
from pathlib import Path
from unittest.mock import patch
from consortium.cli.context import CLIContext
assert 'sqlalchemy' not in sys.modules
with patch('consortium.server.services.paths_service.PathsService._run_preflight_path_validations', side_effect=AssertionError('preflight')):
    with CLIContext(server_data_directory=Path('nonexistent-cli-data')) as context:
        paths = context.paths_service
        assert paths is context.paths_service
        assert paths.server_data_directory == Path('nonexistent-cli-data')
        assert 'consortium.server.server_services' not in sys.modules
        assert 'sqlalchemy' not in sys.modules
        assert context._database_open is False
"""
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == ""
    assert result.stderr == ""


@pytest.mark.parametrize("custom_data_directory", [False, True])
def test_loading_server_config_does_not_construct_services(
    custom_data_directory, tmp_path, monkeypatch
):
    from consortium.server.services.paths_service import PathsService

    monkeypatch.delenv("CONSORTIUM_DATABASE_URL", raising=False)
    monkeypatch.setattr(
        PathsService,
        "__init__",
        Mock(side_effect=AssertionError("PathsService constructed before bootstrap")),
    )
    if custom_data_directory:
        (tmp_path / "server_config.json").write_text(
            json.dumps({"local_port": 12345}), encoding="utf-8"
        )
    else:
        default_config = json.loads(
            (PROJECT_ROOT / "data" / "server" / "server_config.json").read_text(
                encoding="utf-8"
            )
        )
    monkeypatch.chdir(path=tmp_path)
    with CLIContext(
        server_data_directory=tmp_path if custom_data_directory else None
    ) as context:
        config = context.load_server_config()
        assert config.local_port == (
            12345 if custom_data_directory else default_config.get("local_port", 9999)
        )
        assert context._paths_service is None
        assert context._server_services is None
        assert not context._logging_configured


def test_context_builds_directly_caches_and_disposes(tmp_path, monkeypatch):
    from consortium.server import server_services
    from consortium.server.services.logging_service import LoggingService

    real_builder = server_services.build_server_services
    builder = Mock(wraps=real_builder)
    monkeypatch.setattr(server_services, "build_server_services", builder)
    data_directory = tmp_path / "cli-foundation-data"
    with CLIContext(server_data_directory=data_directory) as context:
        services = context.get_server_services()
        assert context.get_server_services() is services
        assert isinstance(services, server_services.ServerServices)
        assert isinstance(services.logging_service, LoggingService)
        for name in (
            "assets_repository_service",
            "artifacts_repository_service",
            "payloads_repository_service",
            "user_accounts_service",
            "database_service",
        ):
            assert getattr(services, name) is not None
        builder.assert_called_once()
        assert builder.call_args.kwargs["server_data_directory"] == data_directory
        assert not services.database_service.is_started
    assert context._server_services is None
    assert not context._database_open


def test_context_aclose_and_failed_build_cleanup(monkeypatch):
    from consortium.server import server_services

    monkeypatch.setattr(
        server_services,
        "build_server_services",
        Mock(side_effect=RuntimeError("build failed")),
    )

    async def exercise():
        context = CLIContext()
        try:
            with pytest.raises(RuntimeError, match="build failed"):
                context.get_server_services()
        finally:
            await context.aclose()
        assert context._server_services is None
        assert not context._database_open

    asyncio.run(exercise())


@pytest.mark.parametrize("verbose", [False, True])
def test_context_logging_is_quiet_unless_verbose(verbose):
    result = _run_python(
        code=f"""
from pathlib import Path
from loguru import logger
from consortium.cli.context import CLIContext
with CLIContext(verbose={verbose!r}) as context:
    services = context.get_server_services()
    assert services.logging_service.get_all_sinks() == []
    logger.debug('cli-diagnostic-marker')
    logger.warning('cli-warning-marker')
logger.debug('closed-context-marker')
"""
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == ""
    assert ("cli-diagnostic-marker" in result.stderr) is verbose
    assert ("cli-warning-marker" in result.stderr) is verbose
    assert "closed-context-marker" not in result.stderr
    assert "Started " not in result.stderr
    if not verbose:
        assert result.stderr == ""


@pytest.mark.parametrize("json_output", [False, True])
def test_repo_list_has_no_startup_logs(json_output):
    result = _run_python(
        code=f"""
from consortium.cli.main import run
raise SystemExit(run(argv={["repo", "list", *(["--json"] if json_output else [])]!r}))
"""
    )
    assert result.returncode == 0, result.stderr
    assert result.stderr == ""
    assert "DEBUG" not in result.stdout
    if json_output:
        assert json.loads(result.stdout)["ok"] is True
    else:
        assert "assets:" in result.stdout


def test_server_startup_logs_use_server_format(tmp_path):
    log_path = tmp_path / "startup.log"
    result = _run_python(
        code=f"""
from consortium.server.models.logging_models import LoggingConfigModel
from consortium.server.models.server_models import ServerConfigModel
from consortium.server.server_services import build_server_services
services = build_server_services(
    server_config=ServerConfigModel(
        local_host='127.0.0.1',
        local_port=9999,
        remote_host_whitelist=[],
        remote_host_blacklist=[],
        server_header=None,
    ),
    logging_config=LoggingConfigModel(level='DEBUG', log_file={str(log_path)!r}, colorize=False),
)
"""
    )
    assert result.returncode == 0, result.stderr
    assert result.stderr == ""
    for content in (result.stdout, log_path.read_text(encoding="utf-8")):
        for service_name in ("Server Config Service", "Paths Service"):
            assert re.search(
                rf"^\d{{4}}-\d{{2}}-\d{{2}}T\d{{2}}:\d{{2}}:\d{{2}}\.\d{{3}}[+-]\d{{2}}:\d{{2}} DEBUG\s+{service_name}: Started {service_name}$",
                content,
                flags=re.MULTILINE,
            ), content


def test_exit_codes_and_errors():
    assert (
        output.EXIT_OK,
        output.EXIT_ERROR,
        output.EXIT_USAGE,
        output.EXIT_CANCELLED,
    ) == (0, 1, 2, 130)
    assert output.CLIUsageError.exit_code == 2
    assert output.CLIOperationError.exit_code == 1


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


def _group_subcommands(module) -> dict[str, argparse.ArgumentParser]:
    root = argparse.ArgumentParser()
    module.register_parser(subparsers=root.add_subparsers())
    group = next(iter(root._subparsers._group_actions[0].choices.values()))
    return dict(group._subparsers._group_actions[0].choices)


@pytest.mark.parametrize("group", ["component", "repo", "account"])
def test_verbose_is_offered_on_direct_commands_but_not_browse(group):
    module = importlib.import_module(f"consortium.cli.commands.{group}")
    for name, parser in _group_subcommands(module).items():
        # Browsers draw a full-screen UI that stderr log lines would corrupt.
        assert ("--verbose" in parser._option_string_actions) is (name != "browse")


@pytest.mark.parametrize("group", ["component", "repo"])
@pytest.mark.parametrize("verbose", [False, True])
def test_direct_commands_pass_verbose_to_the_context(group, verbose, monkeypatch):
    module = importlib.import_module(f"consortium.cli.commands.{group}")
    contexts = []

    def make_context(**kwargs):
        contexts.append(kwargs)
        return CLIContext(**kwargs)

    monkeypatch.setattr(module, "CLIContext", make_context)
    monkeypatch.setattr(module, "execute", Mock(return_value=SimpleNamespace()))
    monkeypatch.setattr(module, "render_result", Mock())

    argv = [group, "list", *(["--verbose"] if verbose else [])]
    assert run(argv=argv) == 0
    assert contexts == [{"verbose": verbose}]


def test_account_context_factory_passes_verbose():
    from consortium.cli.commands import account

    direct = account._make_context(
        arguments=argparse.Namespace(server_config=None, verbose=True)
    )
    # The browser's arguments never carry --verbose.
    browser = account._make_context(arguments=argparse.Namespace(server_config=None))

    assert direct._verbose is True
    assert browser._verbose is False


@pytest.mark.parametrize("verbose", [False, True])
def test_paths_service_logging_is_quiet_unless_verbose(verbose):
    # The component commands only use paths_service, so --verbose must work there too
    # without showing its "Started Paths Service" startup line.
    result = _run_python(
        code=f"""
from loguru import logger
from consortium.cli.context import CLIContext
with CLIContext(verbose={verbose!r}) as context:
    context.paths_service
    logger.debug('paths-diagnostic-marker')
"""
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == ""
    assert ("paths-diagnostic-marker" in result.stderr) is verbose
    assert "Started " not in result.stderr
    if not verbose:
        assert result.stderr == ""
