import argparse
import asyncio
from unittest.mock import AsyncMock, Mock

import pytest

from consortium.cli.commands import server as server_command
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
    monkeypatch.setattr(
        start_server.server_component_dependency_syncer, "main", AsyncMock()
    )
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
        server_factory.assert_called_once_with(services=builder.return_value)
        server.start_server.assert_awaited_once_with()


def test_start_server_uses_default_config_paths(monkeypatch, tmp_path):
    arguments = _server_arguments([])
    load_server = Mock(side_effect=ServerConfigLoadError(message="stop here"))
    monkeypatch.setattr(
        start_server.server_component_dependency_syncer, "main", AsyncMock()
    )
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
        ]
    )
    load_server = Mock(side_effect=ServerConfigLoadError(message="stop here"))
    monkeypatch.setattr(
        start_server.server_component_dependency_syncer, "main", AsyncMock()
    )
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
    }
    assert _server_arguments(["--database", "postgresql+asyncpg://db"]).database == (
        "postgresql+asyncpg://db"
    )
