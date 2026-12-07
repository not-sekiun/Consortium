import argparse
import asyncio
from unittest.mock import AsyncMock, Mock

import pytest

from consortium.server import start_server
from consortium.server.exceptions.infrastructure_exceptions.config_exceptions import (
    LoggingConfigLoadError,
    ServerConfigLoadError,
)


@pytest.mark.parametrize("failing_config", ["server", "logging", None])
def test_start_server_loads_config_and_handles_load_errors(
    failing_config, monkeypatch, capsys
):
    arguments = argparse.Namespace(
        server_config="server.json",
        logging_config="logging.json",
        debug=True,
        reload=False,
    )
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

    load_server.assert_called_once_with("server.json")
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
    arguments = argparse.Namespace(
        server_config=None, logging_config=None, debug=False, reload=False
    )
    load_server = Mock(side_effect=ServerConfigLoadError(message="stop here"))
    monkeypatch.setattr(
        start_server.server_component_dependency_syncer, "main", AsyncMock()
    )
    monkeypatch.setattr(start_server, "default_server_data_directory", lambda: tmp_path)
    monkeypatch.setattr(start_server, "load_server_config", load_server)

    asyncio.run(start_server._start_server(arguments=arguments))

    load_server.assert_called_once_with(tmp_path / "server_config.json")
