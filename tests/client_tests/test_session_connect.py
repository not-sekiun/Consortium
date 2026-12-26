import pytest
import yaml

import consortium.client.commands.core_commands.client_session as session_module
from consortium.client.commands.core_commands.client_session import (
    DisconnectedSessionCommand,
)
from consortium.client.models.context_models import DisconnectedContext
from consortium.client.models.interpreter_signal_models import ContinueSignal
from consortium.client.models.repl_state_model import ReplState
from tests.tls_helpers import TLS_CERTIFICATE

pytestmark = pytest.mark.anyio

# `session connect` fills any detail not given on the command line from a client
# config file (the default one, or one passed with -c), then logs in. These tests run
# the real command against the in-memory server and check who actually logged in.

_FILE_DETAILS = {
    "username": "file-user",
    "password": "file-password",
    "remote_host": "file-host",
    "remote_port": 9999,
}


@pytest.fixture
def default_config(tmp_path, monkeypatch):
    # The default config path is a module constant read at call time; pointing it at a
    # temporary file keeps the test away from the user's real client config.
    config_path = tmp_path / "client.yaml"
    config_path.write_text(
        yaml.safe_dump({"connection": _FILE_DETAILS}), encoding="utf-8"
    )
    monkeypatch.setattr(session_module, "CLIENT_CONFIG_YAML_FILE", config_path)
    return config_path


async def _run_connect(*arguments: str):
    command = DisconnectedSessionCommand()
    argv = ["connect", *arguments]
    context = DisconnectedContext(
        command="session",
        arguments=argv,
        raw_input="session " + " ".join(argv),
        parsed_args=command.parse_arguments(argv),
        repl_state=ReplState(),
    )
    return await command.run(context)


def _only_session(client_sessions):
    (session,) = client_sessions.get_all_client_sessions()
    return session


@pytest.mark.parametrize(
    ("arguments", "overrides"),
    [
        ([], {}),
        (["-u", "cli-user"], {"username": "cli-user"}),
        (["-p", "cli-password"], {"password": "cli-password"}),
        (["-rp", "0"], {"remote_port": 0}),
    ],
)
async def test_default_config_fills_missing_details(
    client_sessions, fake_server, default_config, arguments, overrides
):
    expected = _FILE_DETAILS | overrides

    assert isinstance(await _run_connect(*arguments), ContinueSignal)

    session = _only_session(client_sessions)
    assert session.connected
    assert (session.username, session.remote_host, session.remote_port) == (
        expected["username"],
        expected["remote_host"],
        expected["remote_port"],
    )
    assert fake_server.logins == [
        {"username": expected["username"], "password": expected["password"]}
    ]


async def test_complete_manual_details_do_not_need_a_config(
    client_sessions, fake_server, tmp_path, monkeypatch
):
    # The default config does not exist: complete details must not try to read it.
    monkeypatch.setattr(
        session_module, "CLIENT_CONFIG_YAML_FILE", tmp_path / "missing.yaml"
    )

    await _run_connect(
        "-rh", "cli-host", "-rp", "1234", "-u", "cli-user", "-p", "cli-password"
    )

    session = _only_session(client_sessions)
    assert (session.remote_host, session.remote_port) == ("cli-host", 1234)
    assert fake_server.logins == [{"username": "cli-user", "password": "cli-password"}]


@pytest.mark.parametrize(
    ("config_overrides", "arguments", "expected"),
    [
        ({}, [], (False, None)),
        ({}, ["--tls"], (True, None)),
        (
            {"use_tls": True, "tls_ca_file": TLS_CERTIFICATE},
            [],
            (True, TLS_CERTIFICATE),
        ),
        (
            {"use_tls": True, "tls_ca_file": "missing.pem"},
            ["--tls-ca-file", TLS_CERTIFICATE],
            (True, TLS_CERTIFICATE),
        ),
    ],
)
async def test_tls_settings_come_from_the_flags_or_the_config(
    client_sessions, fake_server, default_config, config_overrides, arguments, expected
):
    default_config.write_text(
        yaml.safe_dump({"connection": _FILE_DETAILS | config_overrides}),
        encoding="utf-8",
    )

    await _run_connect(*arguments)

    session = _only_session(client_sessions)
    for connection in (session.rest_api, session.websockets_api):
        assert (connection.use_tls, connection.tls_ca_file) == expected


async def test_explicit_config_is_used_with_overrides(
    client_sessions, fake_server, default_config, tmp_path
):
    config_path = tmp_path / "explicit.yaml"
    config_path.write_text(
        yaml.safe_dump(
            {"connection": _FILE_DETAILS | {"remote_host": "explicit-host"}}
        ),
        encoding="utf-8",
    )

    await _run_connect("-c", str(config_path), "-u", "cli-user")

    assert _only_session(client_sessions).remote_host == "explicit-host"
    assert fake_server.logins == [{"username": "cli-user", "password": "file-password"}]


@pytest.mark.parametrize("contents", [None, "{", "connection: {username: incomplete}"])
async def test_explicit_invalid_config_is_reported_even_with_complete_manual_details(
    client_sessions, fake_server, tmp_path, capsys, contents
):
    config_path = tmp_path / "invalid.yaml"
    if contents is not None:
        config_path.write_text(contents, encoding="utf-8")

    signal = await _run_connect(
        "-c",
        str(config_path),
        "-rh",
        "cli-host",
        "-rp",
        "1234",
        "-u",
        "cli-user",
        "-p",
        "cli-password",
    )

    assert isinstance(signal, ContinueSignal)
    assert client_sessions.get_all_client_sessions() == []
    assert fake_server.logins == []
    assert config_path.name in capsys.readouterr().out


@pytest.mark.parametrize(
    ("arguments", "config_overrides", "missing_field"),
    [
        # An explicitly empty value is a choice, not a gap for the config to fill.
        (["-u", ""], {}, "username"),
        (["-p", ""], {}, "password"),
        ([], {"password": ""}, "password"),
    ],
)
async def test_empty_details_do_not_connect(
    client_sessions,
    fake_server,
    tmp_path,
    capsys,
    arguments,
    config_overrides,
    missing_field,
):
    config_path = tmp_path / "client.yaml"
    config_path.write_text(
        yaml.safe_dump({"connection": _FILE_DETAILS | config_overrides}),
        encoding="utf-8",
    )

    await _run_connect("-c", str(config_path), *arguments)

    assert client_sessions.get_all_client_sessions() == []
    assert fake_server.logins == []
    assert missing_field in capsys.readouterr().out


@pytest.mark.parametrize(
    "invalid_data",
    [
        [],
        None,
        {"remote_port": "9999"},
        {"remote_port": True},
        {"remote_port": 9999.0},
        {"remote_port": 9999.5},
        {"password": 123},
        {"unexpected": "value"},
    ],
)
async def test_invalid_connection_config_does_not_connect_or_leak_the_password(
    client_sessions, fake_server, tmp_path, capsys, invalid_data
):
    config_path = tmp_path / "invalid.yaml"
    config_data = (
        _FILE_DETAILS | invalid_data if isinstance(invalid_data, dict) else invalid_data
    )
    config_path.write_text(
        yaml.safe_dump({"connection": config_data}), encoding="utf-8"
    )

    await _run_connect("-c", str(config_path))

    assert client_sessions.get_all_client_sessions() == []
    assert fake_server.logins == []
    output = capsys.readouterr().out
    assert config_path.name in output
    assert "file-password" not in output


async def test_rejected_login_reports_the_failure_and_keeps_no_session(
    client_sessions, fake_server, default_config, capsys
):
    fake_server.fail("POST", "/login", 401, "UNAUTHORIZED", "Bad credentials")

    assert isinstance(await _run_connect(), ContinueSignal)

    assert client_sessions.get_all_client_sessions() == []
    assert "file-user" in capsys.readouterr().out
    # The half-opened HTTP session is closed rather than leaked.
    assert all(http_session.closed for http_session in fake_server.http_sessions)
