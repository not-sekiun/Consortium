import asyncio
import io
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from prompt_toolkit.output import ColorDepth
from pydantic import ValidationError
from rich.panel import Panel

import consortium.client.client_config as client_config_module
import consortium.client.start_client as start_client_module
from consortium.cli.main import run
from consortium.cli.output import EXIT_OK, EXIT_USAGE
from consortium.client.client import Client
from consortium.client.exceptions.config_exceptions import ConfigLoadError
from consortium.client.models.alias_models import Alias
from consortium.client.models.client_models import ClientConfig, ServerConfig
from consortium.client.ui import (
    console as client_console,
    messages,
)
from tests.client_tests.conftest import (
    SERVER_DETAILS,
    build_client,
    typed_input,
    write_client_config,
)


@pytest.fixture
def startup(tmp_path, monkeypatch):
    config_path = tmp_path / "client.yaml"
    write_client_config(path=config_path)
    # The client is started through `consortium client`. The REPL it would run is
    # replaced, and so is the logger, whose setup would remove the test run's sinks.
    client = Mock()
    client.run = AsyncMock()
    client_factory = Mock(return_value=client)
    logger = Mock()
    monkeypatch.setattr(start_client_module, "Client", client_factory)
    monkeypatch.setattr(start_client_module, "logger", logger)

    def start(*options: str) -> int:
        return run(argv=["client", "-c", str(config_path), *options])

    return SimpleNamespace(
        config_path=config_path,
        start=start,
        client_factory=client_factory,
        logger=logger,
    )


# The name and details of the server that the client is started with.
def _startup_server(startup) -> tuple[str, ServerConfig]:
    return startup.client_factory.call_args.kwargs["startup_server"]


@pytest.mark.parametrize(
    ("contents", "error"),
    [
        ("servers: {", "is not valid YAML (line 1)"),
        ("servers: {lab: {username: 2026-13-01}}", "is not valid YAML"),
        ("", "(model)"),
        ("[]", "(model)"),
        ("text", "(model)"),
        ("servers:", "servers: "),
        ("servers: {lab: {}}", "servers.lab.username: Field required"),
        ("servers: {two words: {}}", "servers.two words"),
    ],
)
def test_startup_reports_invalid_config(startup, contents, error, capsys):
    startup.config_path.write_text(contents, encoding="utf-8")

    assert startup.start() == EXIT_USAGE

    startup.client_factory.assert_not_called()
    startup.logger.remove.assert_not_called()
    output = capsys.readouterr().out
    assert f"'{startup.config_path}'" in output
    assert "Failed to start client" in output
    assert error in output


@pytest.mark.parametrize(
    ("sections", "error"),
    [
        ({"servers": {"a": SERVER_DETAILS | {"remote_port": "9999"}}}, "remote_port"),
        ({"servers": {"a": SERVER_DETAILS | {"extra": 1}}}, "servers.a.extra"),
        ({"servers": {"a": SERVER_DETAILS | {"password": ["secret"]}}}, "password"),
        ({"logging": {"level": "loud"}}, "logging.level"),
        ({"logging": {"levle": "INFO"}}, "logging.levle"),
        ({"aliases": {"local": {"x": 1}}}, "aliases.local.x"),
        ({"aliases": {"globl": {}}}, "aliases.globl"),
        ({"terminal": {"color": True}}, "terminal.color"),
        ({"terminal": {"symbols": "emoji"}}, "terminal.symbols"),
        ({"extra": {}}, "extra"),
    ],
)
def test_startup_reports_invalid_settings(startup, sections, error, capsys):
    write_client_config(startup.config_path, **sections)

    # An option for the same setting does not hide the mistake in the file.
    startup.start("--port", "1", "--password", "other", "--log-level", "INFO")

    startup.client_factory.assert_not_called()
    output = capsys.readouterr().out
    assert "expected client configuration format" in output
    assert f"  - {error}" in output.replace("servers.a.remote", "remote").replace(
        "servers.a.password", "password"
    )
    assert "secret" not in output


def test_a_yaml_error_does_not_reveal_the_password(startup, capsys):
    startup.config_path.write_text(
        "servers: {lab: {password: *secret}}", encoding="utf-8"
    )

    startup.start()

    output = capsys.readouterr().out
    assert "is not valid YAML (line 1)" in output
    assert "secret" not in output


@pytest.mark.parametrize("debug", [False, True])
def test_startup_preserves_logging_defaults_and_debug_override(startup, debug):
    write_client_config(
        startup.config_path, logging={"log_file": "client.log", "level": "ERROR"}
    )

    startup.start(*(["--debug"] if debug else []))

    config = startup.client_factory.call_args.kwargs["config"]
    assert config.servers["lab"].remote_port == 9999
    startup.client_factory.return_value.run.assert_awaited_once()
    logger = startup.logger
    file_logging = logger.add.call_args_list[1].kwargs
    assert file_logging["sink"] == str(
        client_config_module.CONSORTIUM_ROOT / "client.log"
    )
    assert file_logging["retention"] == 1
    assert file_logging["rotation"] is None
    assert file_logging["level"] == ("DEBUG" if debug else "ERROR")


def test_startup_applies_logging_options_without_a_logging_section(startup, tmp_path):
    startup.start(
        "--log-file",
        str(tmp_path / "flag.log"),
        "--log-rotation",
        "10 MB",
        "--log-retention",
        "none",
    )

    _, file = startup.logger.add.call_args_list
    assert file.kwargs["sink"] == str(tmp_path / "flag.log")
    assert (file.kwargs["rotation"], file.kwargs["retention"]) == ("10 MB", None)


# The output of a test is not a terminal, so `auto` has no color without FORCE_COLOR.
@pytest.mark.parametrize(
    ("setting", "options", "variable", "colored"),
    [
        ("auto", (), None, False),
        ("auto", (), "FORCE_COLOR", True),
        ("always", (), "NO_COLOR", True),
        ("never", (), "FORCE_COLOR", False),
        ("never", ("--color", "always"), None, True),
    ],
)
def test_the_color_setting_applies_to_all_that_the_client_prints(
    startup, monkeypatch, capsys, setting, options, variable, colored
):
    if variable is not None:
        monkeypatch.setenv(variable, "1")
    write_client_config(startup.config_path, terminal={"color": setting})

    startup.start(*options)

    messages.print_error("message")
    assert ("31m" in capsys.readouterr().out) == colored
    assert startup.logger.add.call_args_list[0].kwargs["colorize"] == colored
    # What the prompt draws with.
    assert (ColorDepth.from_env() is ColorDepth.DEPTH_1_BIT) == (not colored)


@pytest.mark.parametrize(
    ("setting", "options", "term", "is_ascii"),
    [
        ("ascii", (), "xterm-256color", True),
        ("unicode", (), "linux", False),
        ("unicode", ("--symbols", "ascii"), "xterm-256color", True),
    ],
)
def test_the_symbols_setting_replaces_what_the_terminal_seems_to_support(
    startup, monkeypatch, capsys, setting, options, term, is_ascii
):
    monkeypatch.setenv("TERM", term)
    write_client_config(startup.config_path, terminal={"symbols": setting})

    startup.start(*options)

    client_console.console.print(Panel("body"))
    shown = capsys.readouterr().out
    assert "body" in shown
    assert shown.isascii() == is_ascii


@pytest.mark.parametrize(
    ("setting", "options", "shown"),
    [
        (None, (), False),
        (None, ("--debug",), False),
        (None, ("--log-traceback-variables",), True),
        (True, (), True),
        (True, ("--no-log-traceback-variables",), False),
    ],
)
def test_tracebacks_show_variables_only_when_enabled(startup, setting, options, shown):
    logging = {"log_file": "client.log"}
    if setting is not None:
        logging["log_traceback_variables"] = setting
    write_client_config(startup.config_path, logging=logging)

    startup.start(*options)

    sinks = startup.logger.add.call_args_list
    assert [sink.kwargs["diagnose"] for sink in sinks] == [shown, shown]
    assert startup.logger.warning.called is shown


def test_startup_enables_api_logging(startup):
    assert startup.start() == EXIT_OK

    startup.logger.enable.assert_called_once_with("consortium.api")


def test_alias_config_preserves_scopes_and_global_precedence(alias_file):
    alias_file.write_text(
        json.dumps(
            {
                "local_aliases": {"local": "help", "shared": "local command"},
                "global_aliases": {"global": "home", "shared": "global command"},
            }
        ),
        encoding="utf-8",
    )

    aliases = client_config_module.load_aliases(alias_file)

    assert aliases == {
        "local": Alias(command="help", is_global=False, source=alias_file),
        "global": Alias(command="home", is_global=True, source=alias_file),
        "shared": Alias(command="global command", is_global=True, source=alias_file),
    }


@pytest.mark.parametrize(
    "contents",
    [
        "invalid JSON",
        "[]",
        "null",
        "{}",
        '{"local_aliases": {}, "global_aliases": {}, "extra": {}}',
        '{"local_aliases": {"a": 1}, "global_aliases": {}}',
        '{"local_aliases": {}, "global_aliases": {"a": false}}',
    ],
)
def test_invalid_alias_config_raises_without_printing(alias_file, contents, capsys):
    alias_file.write_text(contents, encoding="utf-8")

    with pytest.raises(ConfigLoadError) as caught:
        client_config_module.load_aliases(alias_file)

    assert alias_file.name in str(caught.value)
    assert caught.value.__cause__ is not None
    assert capsys.readouterr().out == ""


def test_empty_alias_groups_are_valid(alias_file, capsys):
    alias_file.write_text(
        '{"local_aliases": {}, "global_aliases": {}}', encoding="utf-8"
    )

    assert client_config_module.load_aliases(alias_file) == {}
    assert capsys.readouterr().out == ""


@pytest.mark.anyio
async def test_client_continues_without_aliases_when_loading_fails(
    alias_file, client_sessions, fake_server, capsys
):
    alias_file.write_text("invalid JSON", encoding="utf-8")
    client = build_client(username="user", password="secret")
    assert "Failed to load client aliases" in capsys.readouterr().out

    # The client still connects, runs its prompt and exits normally.
    with typed_input("exit"):
        await asyncio.wait_for(client.run(), 10)

    assert fake_server.calls("POST", "/login", user="user") == 1


def test_client_release_is_loaded_lazily_and_cached(tmp_path, monkeypatch):
    release_path = tmp_path / "release.json"
    release_path.write_text(
        json.dumps(
            {
                "version": "1.2.3",
                "codename": "TestRelease",
                "datetime_released": None,
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(client_config_module, "RELEASE_JSON_FILE", release_path)
    monkeypatch.setattr(client_config_module, "_cached_client_release", None)

    first = client_config_module.get_client_release()
    release_path.unlink()
    second = client_config_module.get_client_release()

    assert first is second
    assert first.version == "1.2.3"
    assert first.codename == "TestRelease"


def test_an_empty_config_path_does_not_stand_for_the_default_file(startup):
    assert run(argv=["client", "-c", ""]) == EXIT_USAGE

    startup.client_factory.assert_not_called()


def test_startup_reports_invalid_release_file(startup, tmp_path, monkeypatch, capsys):
    missing_release = tmp_path / "missing_release.json"
    monkeypatch.setattr(client_config_module, "RELEASE_JSON_FILE", missing_release)
    monkeypatch.setattr(client_config_module, "_cached_client_release", None)

    startup.start()

    startup.client_factory.assert_not_called()
    startup.logger.remove.assert_not_called()
    output = capsys.readouterr().out
    assert "Failed to start client" in output
    assert "client release metadata" in output


def test_startup_applies_command_line_overrides(startup):
    startup.start(
        "--username",
        "alice",
        "--password",
        "alice-secret",
        "--host",
        "10.0.0.5",
        "--port",
        "1234",
        "--tls",
        "--tls-ca-file",
        "ca.pem",
    )

    name, server = _startup_server(startup)
    # No longer the server that the name in the file stands for.
    assert name == ""
    assert (server.username, server.remote_host, server.remote_port) == (
        "alice",
        "10.0.0.5",
        1234,
    )
    assert (server.use_tls, server.tls_ca_file) == (True, str(Path("ca.pem").resolve()))
    assert server.password.get_secret_value() == "alice-secret"
    # The options are for the login at startup only.
    config = startup.client_factory.call_args.kwargs["config"]
    assert config.servers["lab"].username == SERVER_DETAILS["username"]


@pytest.mark.parametrize(
    ("options", "name", "login"),
    [
        ((), "first", ("user", "secret", False)),
        (("--server", "second"), "second", ("other", "other-secret", True)),
        (
            ("--server", "second", "--host", "10.0.0.5"),
            "",
            ("other", "other-secret", True),
        ),
    ],
)
def test_startup_picks_the_first_server_or_the_one_named(startup, options, name, login):
    write_client_config(
        startup.config_path,
        servers={
            "first": SERVER_DETAILS,
            "second": SERVER_DETAILS
            | {"username": "other", "password": "other-secret", "use_tls": True},
        },
    )

    startup.start(*options)

    picked_name, server = _startup_server(startup)
    assert picked_name == name
    password = server.password.get_secret_value()
    assert (server.username, password, server.use_tls) == login


@pytest.mark.parametrize(
    ("servers", "options", "error"),
    [
        ({"lab": SERVER_DETAILS}, ("--server", "prod"), "'prod'"),
        ({"lab": SERVER_DETAILS}, ("--username", "a", "--server", "prod"), "'prod'"),
        # Without a server in the file, the options have to be a whole one.
        ({}, ("--username", "alice"), "remote_host: Field required"),
    ],
)
def test_startup_reports_a_server_it_cannot_pick(
    startup, servers, options, error, capsys
):
    write_client_config(startup.config_path, servers=servers)

    assert startup.start(*options) == EXIT_USAGE

    startup.client_factory.assert_not_called()
    output = capsys.readouterr().out
    assert "Failed to start client" in output
    assert error in output


def test_options_can_give_a_server_that_the_file_does_not_have(startup):
    write_client_config(startup.config_path, servers={})

    startup.start(
        *("--username", "alice", "--password", "alice-secret"),
        *("--host", "10.0.0.5", "--port", "1234"),
    )

    _, server = _startup_server(startup)
    assert (server.username, server.remote_host) == ("alice", "10.0.0.5")


@pytest.mark.anyio
async def test_the_client_starts_disconnected_without_servers(
    alias_file, client_sessions, fake_server
):
    client = Client(config=ClientConfig(), config_path=alias_file, startup_server=None)

    with typed_input("exit"):
        await asyncio.wait_for(client.run(), 10)

    assert fake_server.logins == []


def test_options_can_turn_tls_settings_off(startup):
    write_client_config(
        startup.config_path,
        servers={"lab": SERVER_DETAILS | {"use_tls": True, "tls_ca_file": "ca.pem"}},
    )

    startup.start("--no-tls", "--tls-ca-file", "none")

    _, server = _startup_server(startup)
    assert (server.use_tls, server.tls_ca_file) == (False, None)


def test_a_relative_ca_file_in_the_config_is_found_from_the_project_root(startup):
    write_client_config(
        startup.config_path,
        servers={
            "lab": SERVER_DETAILS
            | {"use_tls": True, "tls_ca_file": "data/client/ca.pem"}
        },
    )

    startup.start()

    _, server = _startup_server(startup)
    assert server.use_tls
    assert server.tls_ca_file == str(
        client_config_module.CONSORTIUM_ROOT / "data" / "client" / "ca.pem"
    )


def test_client_command_reads_a_bare_password_from_stdin(monkeypatch):
    started = Mock()
    monkeypatch.setattr(start_client_module, "main", started)
    monkeypatch.setattr("sys.stdin", io.StringIO("piped-secret\n"))

    run(argv=["client", "--username", "alice", "--password"])

    arguments = vars(started.call_args.kwargs["arguments"])
    assert arguments["password"] == "piped-secret"


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (FileNotFoundError("missing"), "Could not find"),
        (IsADirectoryError("directory"), "is a directory"),
        (PermissionError("denied"), "Permission denied"),
        (OSError("read failed"), "Could not read"),
    ],
)
def test_load_aliases_wraps_filesystem_errors(monkeypatch, error, message, capsys):
    monkeypatch.setattr("builtins.open", Mock(side_effect=error))

    with pytest.raises(ConfigLoadError) as caught:
        client_config_module.load_aliases(path="aliases.json")

    assert message in str(caught.value)
    assert "aliases.json" in str(caught.value)
    assert caught.value.__cause__ is error
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize(
    ("contents", "cause_type", "message"),
    [
        (b"\xff", UnicodeDecodeError, "valid UTF-8 text"),
        (b"invalid JSON", json.JSONDecodeError, "valid JSON data"),
        (b"[]", ValidationError, "expected alias configuration format"),
        (b"{}", ValidationError, "local_aliases"),
    ],
)
def test_load_aliases_wraps_content_errors(
    tmp_path, contents, cause_type, message, capsys
):
    path = tmp_path / "aliases.json"
    path.write_bytes(contents)

    with pytest.raises(ConfigLoadError) as caught:
        client_config_module.load_aliases(path=path)

    assert message in str(caught.value)
    assert str(path) in str(caught.value)
    assert isinstance(caught.value.__cause__, cause_type)
    assert capsys.readouterr().out == ""


def test_logged_text_cannot_control_the_terminal_or_forge_an_entry(tmp_path):
    # In a process of its own, since starting the client replaces the log sinks.
    config_path, log_file = tmp_path / "client.yaml", tmp_path / "client.log"
    write_client_config(path=config_path)
    forged = "2026-12-24T00:00:00.000+0000 INFO     Deleted"
    subprocess.run(
        [
            sys.executable,
            "-c",
            f"""
from loguru import logger
from consortium.cli.main import run
from consortium.client import start_client

class Client:
    def __init__(self, config, config_path, startup_server): pass
    async def run(self):
        logger.error("Callback failed: {{}}", {f"x\n{forged}\x1b[2J\x9b2J\u202e"!r})

start_client.Client = Client
run(argv=["client", "-c", {str(config_path)!r}, "--log-file", {str(log_file)!r}])
""",
        ],
        cwd=Path(__file__).resolve().parents[2],
        check=True,
        capture_output=True,
        timeout=60,
    )
    output = log_file.read_text(encoding="utf-8")
    assert rf"{forged}\x1b[2J\x9b2J\u202e" in output
    assert not any(line.startswith("2026-12-24T00:00") for line in output.splitlines())


def test_the_client_can_print_to_an_output_that_only_takes_ascii(tmp_path):
    # In a process of its own, for a real stdout with that encoding.
    config_path = tmp_path / "client.yaml"
    write_client_config(path=config_path)
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            f"""
import random
from consortium.cli.main import main
from consortium.client import start_client
from consortium.client.ui.banner import display_banner
from consortium.client.ui.formatters import format_list_as_multi_line_bulleted_string

class Client:
    def __init__(self, config, config_path, startup_server): pass
    async def run(self):
        for index in range(2):
            random.choice = lambda banners: banners[index]
            await display_banner()
        start_client.print_info(format_list_as_multi_line_bulleted_string(["item"]))
        start_client.print_info("agent \U0001f600")
        raise RuntimeError("outer") from ValueError("inner")

start_client.Client = Client
main(argv=["client", "-c", {str(config_path)!r}])
""",
        ],
        cwd=Path(__file__).resolve().parents[2],
        env={**os.environ, "PYTHONIOENCODING": "ascii"},
        capture_output=True,
        timeout=60,
    )
    output = result.stdout.decode("ascii")
    assert "[Ad astra!]" in output
    assert "CONSORTIUM" in output
    assert "* item" in output
    assert "`- ValueError: inner" in output
    # Only the name is spelled out: the client has ASCII symbols of its own.
    assert "agent \\U0001f600" in output
    assert output.replace("\\U0001f600", "").count("\\u") == 0
