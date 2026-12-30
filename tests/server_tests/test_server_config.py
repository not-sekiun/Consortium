from pathlib import Path
from unittest.mock import Mock

import pytest
import yaml
from pydantic import SecretStr

from consortium.server.exceptions.infrastructure_exceptions.config_exceptions import (
    ServerConfigLoadError,
)
from consortium.server.models.server_models import ServerConfigFileModel
from consortium.server.server_config import load_server_config


@pytest.fixture(autouse=True)
def clear_database_environment(monkeypatch):
    monkeypatch.delenv("CONSORTIUM_DATABASE_URL", raising=False)


@pytest.fixture
def path(tmp_path) -> Path:
    return tmp_path / "server_config.yaml"


@pytest.mark.parametrize("as_string", [False, True])
def test_accepts_path_or_string(as_string, path):
    path.write_text("{}", encoding="utf-8")

    assert load_server_config(str(path) if as_string else path) == (
        ServerConfigFileModel()
    )


def test_missing_file_is_an_error(path):
    with pytest.raises(ServerConfigLoadError, match="does not exist") as exc_info:
        load_server_config(path)

    assert exc_info.value.detail == {"path": str(path)}
    assert str(path) in exc_info.value.message


def test_missing_ok_uses_defaults(path):
    config = load_server_config(path, missing_ok=True)

    assert config.model_dump() == {
        "server": {
            "local_host": "0.0.0.0",
            "local_port": 9999,
            "remote_host_whitelist": (),
            "remote_host_blacklist": (),
            "server_header": None,
            "rate_limiting": True,
            "api_docs": "local",
            "extensions": {
                "disabled_types": (),
                "timeouts": {
                    "setup": 60,
                    "start": 30,
                    "stop": 30,
                    "cancel": 30,
                    "teardown": 10,
                    "agent_hook": 10,
                    "shutdown": 10,
                },
            },
            "ssl": {"keyfile": None, "certfile": None},
            "sessions": {"lifetime_hours": 24},
            "grpc": {
                "enabled": False,
                "local_host": "127.0.0.1",
                "local_port": 50051,
                "heartbeat_timeout_seconds": 30,
                "max_payload_bytes": 536870912,
                "ssl": {"keyfile": None, "certfile": None, "client_ca_file": None},
                "auth": {"mode": "none", "token": None},
            },
            "database": {
                "url": None,
                "in_memory_admin": {
                    "username": "admin",
                    "password": SecretStr("admin"),
                },
            },
        },
        "terminal": {"color": "auto"},
        "logging": {
            "level": "INFO",
            "log_file": None,
            "rotation": None,
            "retention": 1,
            "log_secrets": False,
            "log_traceback_variables": False,
        },
    }


def test_values_and_utf8(path, tmp_path):
    log_file = tmp_path / "{time}.log"
    path.write_text(
        f"""
server:
  local_host: 127.0.0.1
  local_port: 8080
  remote_host_whitelist: [127.0.0.1, 10.0.0.0/8]
  remote_host_blacklist: ["::1"]
  server_header: 服务器
  database:
    url: sqlite+aiosqlite:///custom.db
    in_memory_admin: {{username: root, password: "0123"}}
terminal:
  color: never
logging:
  level: WARNING
  log_file: '{log_file}'
  rotation: 1 MB
  retention: 3
  log_secrets: true
  log_traceback_variables: true
""",
        encoding="utf-8",
    )

    config = load_server_config(path)

    assert config.server.local_host == "127.0.0.1"
    assert config.server.local_port == 8080
    assert config.server.remote_host_whitelist == ("127.0.0.1", "10.0.0.0/8")
    assert config.server.remote_host_blacklist == ("::1",)
    assert config.server.server_header == "服务器"
    assert config.server.database.url == "sqlite+aiosqlite:///custom.db"
    in_memory_admin = config.server.database.in_memory_admin
    assert in_memory_admin.username == "root"
    assert in_memory_admin.password == SecretStr("0123")
    assert config.terminal.color == "never"
    assert config.logging.model_dump() == {
        "level": "WARNING",
        "log_file": log_file,
        "rotation": "1 MB",
        "retention": 3,
        "log_secrets": True,
        "log_traceback_variables": True,
    }


@pytest.mark.parametrize(
    ("content", "error"),
    [
        ("server: {", r"not valid YAML \(line 1\)"),
        ("server:\n  local_host: a: b", r"not valid YAML \(line 2\)"),
        ("server: {server_header: 2026-13-01}", "not valid YAML"),
        ("", "type=model_type"),
        ("[]", "type=model_type"),
        ("text", "type=model_type"),
        ("server:", "server: .*type=model_type"),
        ("server: {local_port: bad}", "server.local_port: .*type=int_parsing"),
        ("logging: {level: bad}", "logging.level: .*type=literal_error"),
        ("server: {sessions: {lifetime_hours: 0}}", "lifetime_hours: .*greater_than"),
        (
            "server: {extensions: {timeouts: {setup: 0}}}",
            "server.extensions.timeouts.setup: .*greater_than",
        ),
        (
            "server: {sessions: {lifetime_hours: 1000000}}",
            "lifetime_hours: .*less_than_equal",
        ),
        (
            "server: {sessions: {lifetime_hours: .inf}}",
            "server.sessions.lifetime_hours",
        ),
        (
            "server: {sessions: {lifetime_hours: .nan}}",
            "server.sessions.lifetime_hours",
        ),
        ("server: {remote_host_blacklist: [evil.example]}", "remote_host_blacklist"),
        ("server: {remote_host_whitelist: [10.0.0.1/8]}", "remote_host_whitelist"),
        ("server: {api_docs: remote}", "server.api_docs"),
        (
            "server: {database: {in_memory_admin: {username: ' admin'}}}",
            "in_memory_admin.username",
        ),
        ("sever: {}", "sever: .*type=extra_forbidden"),
        ("server: {ssl: {keyfle: a}}", "server.ssl.keyfle: .*type=extra_forbidden"),
        ("logging: {levle: INFO}", "logging.levle: .*type=extra_forbidden"),
    ],
)
@pytest.mark.parametrize("missing_ok", [False, True])
def test_invalid_files_are_typed_errors(content, error, missing_ok, path):
    path.write_text(content, encoding="utf-8")

    with pytest.raises(ServerConfigLoadError, match=error) as exc_info:
        load_server_config(path, missing_ok=missing_ok)

    assert exc_info.value.detail == {"path": str(path)}
    assert str(path) in exc_info.value.message


@pytest.mark.parametrize(
    "content",
    [
        # PyYAML quotes the line, and an undefined alias by its name.
        "server: {database: {url: postgresql://u:hunter2@h/db, url: : }",
        "server: {database: {in_memory_admin: {password: *hunter2}}}",
        # A valid document whose values have the wrong type.
        "server: {database: {url: [postgresql://u:hunter2@h/db]}}",
        "server: {database: {in_memory_admin: {password: [hunter2]}}, local_port: x}",
        "server: {grpc: {auth: {token: [hunter2]}}}",
        "server: {grpc: {auth: {mode: token, token: hunter2}}}",
        # Slips that make the credential, or the end of it, the name of a setting.
        "server: {grpc: {auth: {token:hunter2}}}",
        "server: {grpc: {auth: {token hunter2}}}",
        "server: {grpc: {auth: {token: a,hunter2}}}",
        "server: {database: {in_memory_admin: {password:hunter2}}}",
    ],
)
def test_errors_do_not_reveal_credentials(content, path):
    path.write_text(content, encoding="utf-8")

    with pytest.raises(ServerConfigLoadError) as exc_info:
        load_server_config(path)

    assert "hunter2" not in exc_info.value.message
    assert exc_info.value.__suppress_context__


def test_an_error_does_not_reveal_the_digits_at_the_end_of_a_credential(path):
    path.write_text("server: {grpc: {auth: {token: a, 90210}}}", encoding="utf-8")

    with pytest.raises(ServerConfigLoadError, match="server.grpc.auth: ") as exc_info:
        load_server_config(path)

    assert "90210" not in exc_info.value.message


def test_non_utf8_file_is_a_typed_error(path):
    path.write_bytes(bytes([0xFF, 0xFE]) + b"{}")

    with pytest.raises(ServerConfigLoadError, match="valid UTF-8 text") as exc_info:
        load_server_config(path)

    assert exc_info.value.detail == {"path": str(path)}


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (PermissionError("denied"), "Permission denied"),
        (OSError("read failed"), "Could not read.*read failed"),
    ],
)
@pytest.mark.parametrize("missing_ok", [False, True])
def test_filesystem_errors(error, message, missing_ok, monkeypatch, path):
    monkeypatch.setattr("builtins.open", Mock(side_effect=error))

    with pytest.raises(ServerConfigLoadError, match=message) as exc_info:
        load_server_config(path, missing_ok=missing_ok)

    assert exc_info.value.detail == {"path": str(path)}
    assert str(path) in exc_info.value.message


@pytest.mark.parametrize("environment_url", [None, "", "sqlite+aiosqlite:///env.db"])
def test_database_environment_override(environment_url, monkeypatch, path):
    file_url = "sqlite+aiosqlite:///file.db"
    path.write_text(f"server: {{database: {{url: '{file_url}'}}}}", encoding="utf-8")
    if environment_url is not None:
        monkeypatch.setenv("CONSORTIUM_DATABASE_URL", environment_url)

    config = load_server_config(path)

    assert config.server.database.url == (environment_url or file_url)


def test_database_environment_override_with_missing_ok(monkeypatch, path):
    monkeypatch.setenv("CONSORTIUM_DATABASE_URL", "sqlite+aiosqlite:///env.db")

    config = load_server_config(path, missing_ok=True)

    assert config.server.database.url == "sqlite+aiosqlite:///env.db"


def test_overrides_take_precedence_over_the_environment_and_file(
    monkeypatch, path, tmp_path
):
    certificate, key = tmp_path / "file.crt", tmp_path / "flag.key"
    certificate.touch()
    key.touch()
    path.write_text(
        yaml.safe_dump(
            {
                "server": {
                    "local_port": 8080,
                    "ssl": {"certfile": str(certificate)},
                    "database": {"url": "sqlite+aiosqlite:///file.db"},
                }
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("CONSORTIUM_DATABASE_URL", "sqlite+aiosqlite:///env.db")

    config = load_server_config(
        path,
        overrides={
            "server.database.url": "sqlite+aiosqlite:///flag.db",
            "server.local_host": "::1",
            "server.ssl.keyfile": str(key),
            "logging.level": "DEBUG",
        },
    )

    assert config.server.database.url == "sqlite+aiosqlite:///flag.db"
    assert config.server.local_host == "::1"
    assert config.logging.level == "DEBUG"
    # The settings next to an overridden one keep their values.
    assert config.server.local_port == 8080
    assert config.server.ssl.certfile == certificate
    assert config.server.ssl.keyfile == key


def test_an_override_does_not_hide_an_invalid_file(path):
    path.write_text("logging: {level: invalid}", encoding="utf-8")

    with pytest.raises(ServerConfigLoadError, match="type=literal_error") as exc_info:
        load_server_config(path, overrides={"logging.level": "DEBUG"})

    assert exc_info.value.detail == {"path": str(path)}


def test_invalid_override_is_a_typed_error(path, tmp_path):
    with pytest.raises(ServerConfigLoadError, match="Invalid server option") as error:
        load_server_config(
            path,
            missing_ok=True,
            overrides={"server.ssl.keyfile": str(tmp_path / "missing.pem")},
        )

    assert error.value.detail == {"overrides": ["server.ssl.keyfile"]}
