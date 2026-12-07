from unittest.mock import Mock

import pytest

from consortium.cli.context import CLIContext
from consortium.cli.output import CLIUsageError
from consortium.server import server_config
from consortium.server.exceptions.infrastructure_exceptions.config_exceptions import (
    ServerConfigLoadError,
)


@pytest.mark.parametrize("explicit", [False, True])
def test_context_delegates_config_loading(explicit, monkeypatch, tmp_path):
    path = tmp_path / "custom.json" if explicit else None
    loader = Mock()
    monkeypatch.setattr(server_config, "load_server_config", loader)
    with CLIContext(server_data_directory=tmp_path, server_config_path=path) as context:
        config = context.load_server_config()

    assert config is loader.return_value
    # Only the default path may be missing; a path the user named must exist.
    loader.assert_called_once_with(
        path if explicit else tmp_path / "server_config.json",
        missing_ok=not explicit,
    )


def test_context_translates_config_error(monkeypatch, tmp_path):
    error = ServerConfigLoadError(
        message="Configuration could not be loaded", detail={"path": "custom.json"}
    )
    monkeypatch.setattr(server_config, "load_server_config", Mock(side_effect=error))

    with CLIContext(server_data_directory=tmp_path) as context:
        with pytest.raises(CLIUsageError) as exc_info:
            context.load_server_config()

    assert str(exc_info.value) == error.message
    assert exc_info.value.__suppress_context__
    assert exc_info.value.__cause__ is None
