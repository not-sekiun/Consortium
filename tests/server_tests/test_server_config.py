import json
from pathlib import Path
from unittest.mock import Mock, mock_open

import pytest

from consortium.server.exceptions.infrastructure_exceptions.config_exceptions import (
    LoggingConfigLoadError,
    ServerConfigLoadError,
)
from consortium.server.models.logging_models import LoggingConfigModel
from consortium.server.models.server_models import ServerConfigModel
from consortium.server.server_config import load_logging_config, load_server_config


@pytest.fixture(autouse=True)
def clear_database_environment(monkeypatch):
    monkeypatch.delenv("CONSORTIUM_DATABASE_URL", raising=False)


@pytest.fixture(
    params=[
        (load_server_config, ServerConfigLoadError, "server_config.json"),
        (load_logging_config, LoggingConfigLoadError, "logging_config.json"),
    ],
    ids=["server", "logging"],
)
def loader_case(request):
    return request.param


@pytest.mark.parametrize("as_string", [False, True])
def test_accepts_path_or_string(loader_case, as_string, tmp_path):
    loader, _, filename = loader_case
    path = tmp_path / filename
    path.write_text("{}", encoding="utf-8")

    config = loader(str(path) if as_string else path)

    assert isinstance(config, (ServerConfigModel, LoggingConfigModel))


def test_missing_file_is_an_error(loader_case, tmp_path):
    loader, error_type, filename = loader_case
    path = tmp_path / filename

    with pytest.raises(error_type, match="does not exist") as exc_info:
        loader(path)

    assert exc_info.value.detail == {"path": str(path)}
    assert str(path) in exc_info.value.message


def test_missing_ok_server_config_uses_defaults(tmp_path):
    config = load_server_config(tmp_path / "server_config.json", missing_ok=True)

    assert config.model_dump() == {
        "local_host": "0.0.0.0",
        "local_port": 9999,
        "remote_host_whitelist": (),
        "remote_host_blacklist": (),
        "server_header": None,
        "ssl_keyfile": None,
        "ssl_certfile": None,
        "database": None,
    }


def test_logging_defaults(tmp_path):
    path = tmp_path / "logging_config.json"
    path.write_text("{}", encoding="utf-8")

    config = load_logging_config(path)

    assert config.model_dump() == {
        "level": "INFO",
        "log_file": None,
        "rotation": None,
        "retention": 1,
        "colorize": True,
        "log_secrets": False,
    }


def test_server_config_values_and_utf8(tmp_path):
    path = tmp_path / "server_config.json"
    path.write_text(
        json.dumps(
            {
                "local_host": "127.0.0.1",
                "local_port": 8080,
                "remote_host_whitelist": ["127.0.0.1"],
                "remote_host_blacklist": ["192.0.2.1"],
                "server_header": "\u670d\u52a1\u5668",
                "database": "sqlite+aiosqlite:///custom.db",
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    config = load_server_config(path)

    assert config.local_host == "127.0.0.1"
    assert config.local_port == 8080
    assert config.remote_host_whitelist == ("127.0.0.1",)
    assert config.remote_host_blacklist == ("192.0.2.1",)
    assert config.server_header == "\u670d\u52a1\u5668"
    assert config.database == "sqlite+aiosqlite:///custom.db"


def test_logging_config_values(tmp_path):
    path = tmp_path / "logging_config.json"
    values = {
        "level": "WARNING",
        "log_file": str(tmp_path / "server.log"),
        "rotation": "1 MB",
        "retention": 3,
        "colorize": False,
        "log_secrets": True,
    }
    path.write_text(json.dumps(values), encoding="utf-8")

    config = load_logging_config(path)

    assert config.model_dump() == {**values, "log_file": Path(values["log_file"])}


def test_files_are_opened_with_utf8(loader_case, monkeypatch, tmp_path):
    loader, _, filename = loader_case
    path = tmp_path / filename
    open_mock = mock_open(read_data="{}")
    monkeypatch.setattr("builtins.open", open_mock)

    loader(path)

    open_mock.assert_called_once_with(path, encoding="utf-8")


@pytest.mark.parametrize(
    ("content", "error_type_code"),
    [
        ("{", "json_invalid"),
        ("", "json_invalid"),
        ("[]", "model_type"),
        ("null", "model_type"),
        ('"text"', "model_type"),
        ("42", "model_type"),
        ("true", "model_type"),
    ],
)
def test_invalid_json_roots(loader_case, content, error_type_code, tmp_path):
    loader, error_type, filename = loader_case
    path = tmp_path / filename
    path.write_text(content, encoding="utf-8")

    with pytest.raises(error_type, match=f"type={error_type_code}") as exc_info:
        loader(path)

    assert exc_info.value.detail == {"path": str(path)}
    assert str(path) in exc_info.value.message


def test_non_utf8_file_is_a_typed_error(loader_case, tmp_path):
    loader, error_type, filename = loader_case
    path = tmp_path / filename
    path.write_bytes(bytes([0xFF, 0xFE]) + b"{}")

    with pytest.raises(error_type, match="valid UTF-8 text") as exc_info:
        loader(path)

    assert exc_info.value.detail == {"path": str(path)}


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (PermissionError("denied"), "Permission denied"),
        (OSError("read failed"), "Could not read.*read failed"),
    ],
)
def test_filesystem_errors(loader_case, error, message, monkeypatch, tmp_path):
    loader, error_type, filename = loader_case
    path = tmp_path / filename
    monkeypatch.setattr("builtins.open", Mock(side_effect=error))

    with pytest.raises(error_type, match=message) as exc_info:
        loader(path)

    assert exc_info.value.detail == {"path": str(path)}
    assert str(path) in exc_info.value.message


@pytest.mark.parametrize("content", ["{", "[]", '{"local_port": "bad"}'])
def test_missing_ok_does_not_ignore_invalid_files(content, tmp_path):
    path = tmp_path / "server_config.json"
    path.write_text(content, encoding="utf-8")

    with pytest.raises(ServerConfigLoadError) as exc_info:
        load_server_config(path, missing_ok=True)

    assert exc_info.value.detail == {"path": str(path)}


@pytest.mark.parametrize("error", [PermissionError("denied"), OSError("read failed")])
def test_missing_ok_does_not_ignore_read_errors(error, monkeypatch, tmp_path):
    monkeypatch.setattr("builtins.open", Mock(side_effect=error))

    with pytest.raises(ServerConfigLoadError):
        load_server_config(tmp_path / "server_config.json", missing_ok=True)


@pytest.mark.parametrize(
    ("loader", "error_type", "values", "field", "error_code"),
    [
        (
            load_server_config,
            ServerConfigLoadError,
            {"local_port": "bad"},
            "local_port",
            "int_parsing",
        ),
        (
            load_logging_config,
            LoggingConfigLoadError,
            {"level": "bad"},
            "level",
            "literal_error",
        ),
    ],
)
def test_validation_errors_are_formatted(
    loader, error_type, values, field, error_code, tmp_path
):
    path = tmp_path / "config.json"
    path.write_text(json.dumps(values), encoding="utf-8")

    with pytest.raises(error_type) as exc_info:
        loader(path)

    assert exc_info.value.detail == {"path": str(path)}
    assert str(path) in exc_info.value.message
    assert "1 validation error:" in exc_info.value.message
    assert f"  - {field}:" in exc_info.value.message
    assert f"(type={error_code})" in exc_info.value.message


@pytest.mark.parametrize("environment_url", [None, "", "sqlite+aiosqlite:///env.db"])
def test_database_environment_override(environment_url, monkeypatch, tmp_path):
    file_url = "sqlite+aiosqlite:///file.db"
    path = tmp_path / "server_config.json"
    path.write_text(json.dumps({"database": file_url}), encoding="utf-8")
    if environment_url is not None:
        monkeypatch.setenv("CONSORTIUM_DATABASE_URL", environment_url)

    config = load_server_config(path)

    assert config.database == (environment_url or file_url)


def test_database_environment_override_with_missing_ok(monkeypatch, tmp_path):
    monkeypatch.setenv("CONSORTIUM_DATABASE_URL", "sqlite+aiosqlite:///env.db")

    config = load_server_config(tmp_path / "server_config.json", missing_ok=True)

    assert config.database == "sqlite+aiosqlite:///env.db"


@pytest.mark.parametrize("values", [{}, {"level": "ERROR"}])
def test_debug_overrides_configured_logging_level(values, tmp_path):
    path = tmp_path / "logging_config.json"
    path.write_text(json.dumps(values), encoding="utf-8")

    config = load_logging_config(path, debug=True)

    assert config.level == "DEBUG"


def test_debug_still_rejects_invalid_configured_logging_level(tmp_path):
    path = tmp_path / "logging_config.json"
    path.write_text(json.dumps({"level": "invalid"}), encoding="utf-8")

    with pytest.raises(LoggingConfigLoadError, match="type=literal_error") as exc_info:
        load_logging_config(path, debug=True)

    assert exc_info.value.detail == {"path": str(path)}


def test_overrides_take_precedence_over_the_environment_and_file(monkeypatch, tmp_path):
    path = tmp_path / "server_config.json"
    path.write_text(
        json.dumps({"local_port": 8080, "database": "sqlite+aiosqlite:///file.db"}),
        encoding="utf-8",
    )
    monkeypatch.setenv("CONSORTIUM_DATABASE_URL", "sqlite+aiosqlite:///env.db")

    assert load_server_config(path).database == "sqlite+aiosqlite:///env.db"
    config = load_server_config(
        path,
        overrides={"database": "sqlite+aiosqlite:///flag.db", "local_host": "::1"},
    )

    assert config.database == "sqlite+aiosqlite:///flag.db"
    assert config.local_host == "::1"
    assert config.local_port == 8080


def test_invalid_override_is_a_typed_error(tmp_path):
    with pytest.raises(ServerConfigLoadError, match="Invalid server option") as error:
        load_server_config(
            tmp_path / "server_config.json",
            missing_ok=True,
            overrides={"ssl_keyfile": str(tmp_path / "missing.pem")},
        )

    assert error.value.detail == {"overrides": ["ssl_keyfile"]}
