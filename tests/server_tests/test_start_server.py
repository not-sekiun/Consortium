import argparse
import asyncio
import io
from unittest.mock import AsyncMock, Mock

import pytest
from loguru import logger
from pydantic import SecretStr

from consortium.api.models.user_account_models import MAX_PASSWORD_LENGTH
from consortium.cli.commands import server as server_command
from consortium.cli.commands.common import PASSWORD_FROM_INPUT
from consortium.cli.output import EXIT_USAGE
from consortium.server import start_server
from consortium.server.exceptions.infrastructure_exceptions.config_exceptions import (
    LoggingConfigLoadError,
    ServerConfigLoadError,
)


def _server_arguments(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    server_command.register_parser(subparsers=parser.add_subparsers())
    return parser.parse_args(["server", *argv])


@pytest.mark.parametrize("failing_config", ["server", "logging", None])
def test_start_server_loads_config_and_handles_load_errors(
    failing_config, monkeypatch, capsys
):
    arguments = _server_arguments(["-s", "server.json", "-l", "logging.json", "-d"])
    server_config = Mock()
    logging_config = Mock()
    load_server = Mock(return_value=server_config)
    load_logging = Mock(return_value=logging_config)
    if failing_config == "server":
        load_server.side_effect = ServerConfigLoadError(message="Server config failed")
    elif failing_config == "logging":
        load_logging.side_effect = LoggingConfigLoadError(
            message="Logging config failed"
        )
    builder = Mock()
    server = Mock(start_server=AsyncMock())
    server_factory = Mock(return_value=server)
    monkeypatch.setattr(start_server, "load_server_config", load_server)
    monkeypatch.setattr(start_server, "load_logging_config", load_logging)
    monkeypatch.setattr(start_server, "build_server_services", builder)
    monkeypatch.setattr(start_server, "Server", server_factory)

    asyncio.run(start_server._start_server(arguments=arguments))

    load_server.assert_called_once_with("server.json", overrides={})
    if failing_config == "server":
        load_logging.assert_not_called()
    else:
        load_logging.assert_called_once_with("logging.json", debug=True)
    if failing_config:
        assert capsys.readouterr().out == (
            f"Failed to start server. {failing_config.capitalize()} config failed\n"
        )
        builder.assert_not_called()
        server_factory.assert_not_called()
    else:
        assert capsys.readouterr().out == ""
        builder.assert_called_once_with(
            server_config=server_config, logging_config=logging_config
        )
        server_factory.assert_called_once_with(
            services=builder.return_value,
            in_memory_admin_username="admin",
            in_memory_admin_password=SecretStr("admin"),
        )
        server.start_server.assert_awaited_once_with()


def test_start_server_uses_default_config_paths(monkeypatch, tmp_path):
    arguments = _server_arguments([])
    load_server = Mock(side_effect=ServerConfigLoadError(message="stop here"))
    monkeypatch.setattr(start_server, "default_server_data_directory", lambda: tmp_path)
    monkeypatch.setattr(start_server, "load_server_config", load_server)

    asyncio.run(start_server._start_server(arguments=arguments))

    load_server.assert_called_once_with(tmp_path / "server_config.json", overrides={})


def test_start_server_passes_command_line_overrides(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    arguments = _server_arguments(
        [
            "--host",
            "127.0.0.1",
            "--port",
            "1234",
            "--whitelist",
            "10.0.0.1",
            "--whitelist",
            "10.0.0.2",
            "--blacklist",
            "10.0.0.3",
            "--server-header",
            "nginx",
            "--ssl-keyfile",
            "key.pem",
            "--ssl-certfile",
            "cert.pem",
            "-db",
            "--disable-extensions",
            "plugin",
            "--disable-extensions",
            "event-hook",
        ]
    )
    load_server = Mock(side_effect=ServerConfigLoadError(message="stop here"))
    monkeypatch.setattr(start_server, "load_server_config", load_server)

    asyncio.run(start_server._start_server(arguments=arguments))

    assert load_server.call_args.kwargs["overrides"] == {
        "local_host": "127.0.0.1",
        "local_port": 1234,
        "remote_host_whitelist": ["10.0.0.1", "10.0.0.2"],
        "remote_host_blacklist": ["10.0.0.3"],
        "server_header": "nginx",
        "ssl_keyfile": str(tmp_path.resolve() / "key.pem"),
        "ssl_certfile": str(tmp_path.resolve() / "cert.pem"),
        "database": "sqlite+aiosqlite:///:memory:",
        "disabled_extension_types": ["plugin", "event-hook"],
    }
    assert _server_arguments(["--database", "postgresql+asyncpg://db"]).database == (
        "postgresql+asyncpg://db"
    )


@pytest.mark.parametrize(
    ("database", "warns"),
    [
        (None, False),
        ("sqlite+aiosqlite:///:memory:", False),
        ("postgresql+asyncpg://db/consortium", True),
    ],
)
def test_start_server_passes_in_memory_admin_options(
    database, warns, monkeypatch, tmp_path
):
    arguments = _server_arguments(
        ["--admin-username", "root", "--admin-password", "hunter2"]
    )
    server_config = Mock(database=database)
    server = Mock(start_server=AsyncMock())
    server_factory = Mock(return_value=server)
    monkeypatch.setattr(start_server, "default_server_data_directory", lambda: tmp_path)
    monkeypatch.setattr(
        start_server, "load_server_config", Mock(return_value=server_config)
    )
    monkeypatch.setattr(start_server, "load_logging_config", Mock())
    monkeypatch.setattr(start_server, "build_server_services", Mock())
    monkeypatch.setattr(start_server, "Server", server_factory)
    warnings: list[str] = []
    sink_id = logger.add(lambda message: warnings.append(str(message)), level="WARNING")
    try:
        asyncio.run(start_server._start_server(arguments=arguments))
    finally:
        logger.remove(sink_id)

    kwargs = server_factory.call_args.kwargs
    assert kwargs["in_memory_admin_username"] == "root"
    assert kwargs["in_memory_admin_password"].get_secret_value() == "hunter2"
    assert any("only apply to an in-memory database" in w for w in warnings) is warns


@pytest.mark.parametrize(
    ("flags", "expected"),
    [
        ([], {"plugin"}),
        # The flag replaces the field, as the other overrides do.
        (["--disable-extensions", "agent"], {"agent"}),
        (
            ["--disable-extensions", "all"],
            {"plugin", "event-hook", "listener", "agent"},
        ),
    ],
)
def test_the_dependency_sync_skips_the_disabled_extension_types(
    monkeypatch, tmp_path, flags, expected
):
    path = tmp_path / "server.json"
    path.write_text(
        '{"local_host": "127.0.0.1", "disabled_extension_types": ["plugin"]}',
        encoding="utf-8",
    )
    sync = AsyncMock()
    monkeypatch.setattr(start_server.server_extension_dependency_syncer, "main", sync)

    start_server.sync_extension_dependencies(
        arguments=_server_arguments(argv=["-s", str(path), *flags])
    )

    sync.assert_awaited_once()
    assert set(sync.await_args.kwargs["disabled_types"]) == expected


def test_the_server_command_refuses_an_unknown_extension_type(capsys):
    with pytest.raises(SystemExit):
        _server_arguments(argv=["--disable-extensions", "plugins"])
    assert "invalid choice: 'plugins'" in capsys.readouterr().err


def test_an_invalid_server_config_stops_startup_before_the_dependency_sync(
    monkeypatch, tmp_path, capsys
):
    sync = AsyncMock()
    monkeypatch.setattr(start_server.server_extension_dependency_syncer, "main", sync)

    with pytest.raises(SystemExit) as exited:
        start_server.sync_extension_dependencies(
            arguments=_server_arguments(argv=["-s", str(tmp_path / "missing.json")])
        )

    assert exited.value.code == 1
    assert "does not exist" in capsys.readouterr().out
    sync.assert_not_called()


@pytest.mark.parametrize("reload", [False, True])
def test_server_command_reads_a_bare_admin_password_from_stdin(reload, monkeypatch):
    from consortium.cli.main import run

    stdin = io.StringIO("piped-secret\n")
    # The sync can restart the server with the same arguments, so it has to run
    # before the password is read from standard input.
    stdin_positions_at_sync = []
    sync = Mock(
        side_effect=lambda arguments: stdin_positions_at_sync.append(stdin.tell())
    )
    started = Mock()
    monkeypatch.setattr(start_server, "sync_extension_dependencies", sync)
    monkeypatch.setattr(start_server, "main", started)
    monkeypatch.setattr("sys.stdin", stdin)

    run(argv=["server", "--admin-password", *(["--reload"] if reload else [])])

    assert stdin_positions_at_sync == [0]
    # With --reload the server subprocess reads the password itself.
    expected = PASSWORD_FROM_INPUT if reload else "piped-secret"
    assert started.call_args.kwargs["arguments"].admin_password == expected


def test_server_command_refuses_an_overlong_admin_password(monkeypatch, capsys):
    from consortium.cli.main import run

    sync = Mock()
    started = Mock()
    monkeypatch.setattr(start_server, "sync_extension_dependencies", sync)
    monkeypatch.setattr(start_server, "main", started)
    too_long = "x" * (MAX_PASSWORD_LENGTH + 1)

    assert run(argv=["server", "--admin-password", too_long]) == EXIT_USAGE

    # Refused before the dependency sync, which could restart the server.
    sync.assert_not_called()
    started.assert_not_called()
    assert too_long not in capsys.readouterr().err
