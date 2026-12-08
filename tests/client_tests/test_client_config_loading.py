import io
import json
from argparse import ArgumentParser, Namespace
from unittest.mock import AsyncMock, Mock

import pytest
from pydantic import ValidationError

import consortium.client.client as client_module
import consortium.client.client_config as client_config_module
import consortium.client.start_client as start_client_module
from consortium.cli.commands import client as client_command
from consortium.client.client import Client
from consortium.client.exceptions.config_exceptions import ConfigLoadError
from consortium.client.models.alias_models import Alias
from consortium.client.models.client_models import ClientConfig


@pytest.fixture
def startup(tmp_path, monkeypatch):
    config_path = tmp_path / "client.json"
    config_path.write_text(
        json.dumps(
            {
                "username": "user",
                "password": "secret",
                "remote_host": "localhost",
                "remote_port": 9999,
            }
        ),
        encoding="utf-8",
    )
    logging_path = tmp_path / "logging.json"
    logging_path.write_text("{}", encoding="utf-8")
    client = Mock()
    client.run = AsyncMock()
    client_factory = Mock(return_value=client)
    logger = Mock()
    monkeypatch.setattr(start_client_module, "Client", client_factory)
    monkeypatch.setattr(start_client_module, "logger", logger)
    arguments = _client_arguments(["-c", str(config_path), "-l", str(logging_path)])
    return arguments, client_factory, logger


def _client_arguments(argv: list[str]) -> Namespace:
    parser = ArgumentParser()
    client_command.register_parser(subparsers=parser.add_subparsers())
    return parser.parse_args(["client", *argv])


@pytest.mark.anyio
@pytest.mark.parametrize("config_kind", ["client", "logging"])
@pytest.mark.parametrize("contents", ["invalid JSON", "[]", "null", '"text"'])
async def test_startup_reports_invalid_config(startup, config_kind, contents, capsys):
    arguments, client_factory, logger = startup
    config_path = getattr(arguments, f"{config_kind}_config")
    with open(config_path, "w", encoding="utf-8") as file:
        file.write(contents)

    await start_client_module._start_client(arguments)

    client_factory.assert_not_called()
    logger.remove.assert_not_called()
    output = capsys.readouterr().out
    assert f"'{config_path}'" in output
    assert "Failed to start client" in output


@pytest.mark.anyio
@pytest.mark.parametrize("invalid_fields", [{"remote_port": "9999"}, {"extra": 1}])
async def test_startup_uses_the_connection_config_contract(
    startup, invalid_fields, capsys
):
    arguments, client_factory, _ = startup
    with open(arguments.client_config, encoding="utf-8") as file:
        config = json.load(file)
    with open(arguments.client_config, "w", encoding="utf-8") as file:
        json.dump(config | invalid_fields, file)

    await start_client_module._start_client(arguments)

    client_factory.assert_not_called()
    output = capsys.readouterr().out
    assert "expected client configuration format" in output
    assert "secret" not in output


@pytest.mark.anyio
@pytest.mark.parametrize("debug", [False, True])
async def test_startup_preserves_logging_defaults_and_debug_override(startup, debug):
    arguments, client_factory, logger = startup
    arguments.debug = debug
    with open(arguments.logging_config, "w", encoding="utf-8") as file:
        json.dump({"log_file": "client.log", "level": "ERROR"}, file)

    await start_client_module._start_client(arguments)

    config = client_factory.call_args.kwargs["client_config"]
    assert config.remote_port == 9999
    client_factory.return_value.run.assert_awaited_once()
    file_logging = logger.add.call_args_list[1].kwargs
    assert file_logging["sink"] == str(
        start_client_module.CONSORTIUM_ROOT / "client.log"
    )
    assert file_logging["retention"] == 1
    assert file_logging["rotation"] is None
    assert file_logging["level"] == ("DEBUG" if debug else "ERROR")
    assert logger.add.call_args_list[0].kwargs["colorize"] is True


@pytest.fixture
def aliases_path(tmp_path, monkeypatch):
    path = tmp_path / "aliases.json"
    monkeypatch.setattr(client_module.client_config_module, "ALIASES_JSON_FILE", path)
    return path


def test_alias_config_preserves_scopes_and_global_precedence(aliases_path):
    aliases_path.write_text(
        json.dumps(
            {
                "local_aliases": {"local": "help", "shared": "local command"},
                "global_aliases": {"global": "home", "shared": "global command"},
            }
        ),
        encoding="utf-8",
    )

    aliases = client_config_module.load_aliases(aliases_path)

    assert aliases == {
        "local": Alias(command="help", is_global=False),
        "global": Alias(command="home", is_global=True),
        "shared": Alias(command="global command", is_global=True),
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
def test_invalid_alias_config_raises_without_printing(aliases_path, contents, capsys):
    aliases_path.write_text(contents, encoding="utf-8")

    with pytest.raises(ConfigLoadError) as caught:
        client_config_module.load_aliases(aliases_path)

    assert aliases_path.name in str(caught.value)
    assert caught.value.__cause__ is not None
    assert capsys.readouterr().out == ""


def test_empty_alias_groups_are_valid(aliases_path, capsys):
    aliases_path.write_text(
        '{"local_aliases": {}, "global_aliases": {}}', encoding="utf-8"
    )

    assert client_config_module.load_aliases(aliases_path) == {}
    assert capsys.readouterr().out == ""


def test_client_continues_without_aliases_when_loading_fails(aliases_path, capsys):
    client = Client(
        ClientConfig(
            username="user",
            password="secret",
            remote_host="localhost",
            remote_port=9999,
        )
    )

    assert client._repl_state.aliases == {}
    assert "Failed to load client aliases" in capsys.readouterr().out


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

    assert not hasattr(client_config_module, "CLIENT_RELEASE")

    first = client_config_module.get_client_release()
    release_path.unlink()
    second = client_config_module.get_client_release()

    assert first is second
    assert first.version == "1.2.3"
    assert first.codename == "TestRelease"


@pytest.mark.anyio
async def test_startup_reports_invalid_release_file(
    startup, tmp_path, monkeypatch, capsys
):
    arguments, client_factory, logger = startup
    missing_release = tmp_path / "missing_release.json"
    monkeypatch.setattr(client_config_module, "RELEASE_JSON_FILE", missing_release)
    monkeypatch.setattr(client_config_module, "_cached_client_release", None)

    await start_client_module._start_client(arguments)

    client_factory.assert_not_called()
    logger.remove.assert_not_called()
    output = capsys.readouterr().out
    assert "Failed to start client" in output
    assert "client release metadata" in output


@pytest.mark.anyio
async def test_startup_applies_command_line_overrides(startup, capsys):
    arguments, client_factory, _ = startup
    overridden = _client_arguments(
        [
            "-c",
            arguments.client_config,
            "-l",
            arguments.logging_config,
            "--username",
            "alice",
            "--password",
            "alice-secret",
            "--host",
            "10.0.0.5",
            "--port",
            "1234",
        ]
    )

    await start_client_module._start_client(overridden)

    config = client_factory.call_args.kwargs["client_config"]
    assert (config.username, config.remote_host, config.remote_port) == (
        "alice",
        "10.0.0.5",
        1234,
    )
    assert config.password.get_secret_value() == "alice-secret"


def test_client_command_reads_a_bare_password_from_stdin(monkeypatch):
    from consortium.cli.main import run

    started = Mock()
    monkeypatch.setattr(start_client_module, "main", started)
    monkeypatch.setattr("sys.stdin", io.StringIO("piped-secret\n"))

    run(argv=["client", "--username", "alice", "--password"])

    assert started.call_args.kwargs["arguments"].password == "piped-secret"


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
