import pytest
import yaml

from consortium.client.commands.core_commands.client_session import (
    DisconnectedSessionCommand,
)
from consortium.client.models.client_models import ServerConfig
from consortium.client.models.context_models import DisconnectedContext
from consortium.client.models.interpreter_signal_models import ContinueSignal
from consortium.client.models.repl_state_model import ReplState
from tests.tls_helpers import TLS_CERTIFICATE

pytestmark = pytest.mark.anyio

# `session connect` takes a server of the client configuration (the one the client was
# started with, or one passed with -c), replaces the details given on the command line,
# then logs in. These tests run the real command against the in-memory server and check
# who actually logged in.

_FILE_DETAILS = {
    "username": "file-user",
    "password": "file-password",
    "remote_host": "file-host",
    "remote_port": 9999,
}


_PROD = {
    "username": "prod-user",
    "password": "prod-password",
    "remote_host": "prod-host",
    "use_tls": True,
}


# The servers of the configuration that the client was started with.
@pytest.fixture
def known_servers(client_sessions):
    client_sessions.servers = {
        "lab": ServerConfig(**_FILE_DETAILS),
        "prod": ServerConfig(**_FILE_DETAILS | _PROD),
    }
    return client_sessions.servers


async def _run_connect(*arguments: str):
    return await _run_session("connect", *arguments)


async def _run_session(*arguments: str):
    command = DisconnectedSessionCommand()
    argv = list(arguments)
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
        (["prod"], _PROD),
        (
            ["prod", "-u", "cli-user"],
            _PROD | {"username": "cli-user"},
        ),
    ],
)
async def test_a_known_server_fills_missing_details(
    client_sessions, fake_server, known_servers, arguments, overrides
):
    expected = _FILE_DETAILS | overrides

    assert isinstance(await _run_connect(*arguments), ContinueSignal)

    session = _only_session(client_sessions)
    assert session.connected
    assert session.use_tls == expected.get("use_tls", False)
    assert (session.username, session.remote_host, session.remote_port) == (
        expected["username"],
        expected["remote_host"],
        expected["remote_port"],
    )
    assert fake_server.logins == [
        {"username": expected["username"], "password": expected["password"]}
    ]


# With other details, the session is not on the server that the name stands for.
@pytest.mark.parametrize(
    ("arguments", "name"),
    [([], "lab"), (["prod"], "prod"), (["prod", "-rh", "other-host"], "")],
)
async def test_a_session_is_named_after_the_server_it_is_on(
    client_sessions, fake_server, known_servers, arguments, name
):
    await _run_connect(*arguments)

    assert _only_session(client_sessions).name == name


@pytest.mark.parametrize("arguments", [["other"], ["other", "-u", "cli-user"]])
async def test_an_unknown_server_name_is_reported(
    client_sessions, fake_server, known_servers, capsys, arguments
):
    assert isinstance(await _run_connect(*arguments), ContinueSignal)

    assert fake_server.logins == []
    output = capsys.readouterr().out
    assert all(name in output for name in ("other", "lab", "prod"))


async def test_the_known_servers_are_listed_without_their_passwords(
    known_servers, capsys
):
    await _run_session("servers")

    output = capsys.readouterr().out
    assert all(text in output for text in ("lab", "prod", "prod-host", "file-user"))
    assert "file-password" not in output
    assert "prod-password" not in output


async def test_an_empty_config_path_does_not_stand_for_the_default_file(
    client_sessions, fake_server, config_file
):
    assert isinstance(await _run_connect("-c", ""), ContinueSignal)

    assert fake_server.logins == []


async def test_complete_manual_details_leave_out_the_known_servers(
    client_sessions, fake_server
):
    client_sessions.servers = {"lab": ServerConfig(**_FILE_DETAILS, use_tls=True)}

    await _run_connect(
        "-rh", "cli-host", "-rp", "1234", "-u", "cli-user", "-p", "cli-password"
    )

    session = _only_session(client_sessions)
    assert (session.remote_host, session.remote_port) == ("cli-host", 1234)
    assert not session.use_tls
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
    client_sessions, fake_server, config_overrides, arguments, expected
):
    client_sessions.servers = {"lab": ServerConfig(**_FILE_DETAILS | config_overrides)}

    await _run_connect(*arguments)

    session = _only_session(client_sessions)
    for connection in (session.rest_api, session.websockets_api):
        assert (connection.use_tls, connection.tls_ca_file) == expected


async def test_explicit_config_is_used_with_overrides(
    client_sessions, fake_server, known_servers, tmp_path
):
    config_path = tmp_path / "explicit.yaml"
    config_path.write_text(
        yaml.safe_dump(
            {"servers": {"lab": _FILE_DETAILS | {"remote_host": "explicit-host"}}}
        ),
        encoding="utf-8",
    )

    await _run_connect("-c", str(config_path), "-u", "cli-user")

    assert _only_session(client_sessions).remote_host == "explicit-host"
    assert fake_server.logins == [{"username": "cli-user", "password": "file-password"}]


@pytest.mark.parametrize(
    "contents", [None, "{", "servers: {lab: {username: incomplete}}"]
)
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
        (["--tls-ca-file", ""], {}, "tls_ca_file"),
        (
            ["--tls-ca-file", ""],
            {"use_tls": True, "tls_ca_file": TLS_CERTIFICATE},
            "tls_ca_file",
        ),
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
        yaml.safe_dump({"servers": {"lab": _FILE_DETAILS | config_overrides}}),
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
        yaml.safe_dump({"servers": {"lab": config_data}}), encoding="utf-8"
    )

    await _run_connect("-c", str(config_path))

    assert client_sessions.get_all_client_sessions() == []
    assert fake_server.logins == []
    output = capsys.readouterr().out
    assert config_path.name in output
    assert "file-password" not in output


async def test_rejected_login_reports_the_failure_and_keeps_no_session(
    client_sessions, fake_server, known_servers, capsys
):
    fake_server.fail("POST", "/login", 401, "UNAUTHORIZED", "Bad credentials")

    assert isinstance(await _run_connect(), ContinueSignal)

    assert client_sessions.get_all_client_sessions() == []
    assert "file-user" in capsys.readouterr().out
    # The half-opened HTTP session is closed rather than leaked.
    assert all(http_session.closed for http_session in fake_server.http_sessions)
