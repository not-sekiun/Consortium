import argparse
import asyncio
import functools
import io
import os
import signal
import sqlite3
import subprocess
import sys
from unittest.mock import AsyncMock, Mock

import pytest
from loguru import logger

from consortium.api.models.user_account_models import MAX_PASSWORD_LENGTH
from consortium.cli.commands import server as server_command
from consortium.cli.commands.common import PASSWORD_FROM_INPUT
from consortium.cli.output import EXIT_USAGE
from consortium.server import server_reloader, start_server
from consortium.server.exceptions.infrastructure_exceptions.config_exceptions import (
    ServerConfigLoadError,
)


def _server_arguments(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    server_command.register_parser(subparsers=parser.add_subparsers())
    return parser.parse_args(["server", *argv])


def test_start_server_hands_each_section_to_the_services(monkeypatch, capsys):
    config = Mock()
    load_server = Mock(return_value=config)
    builder = Mock()
    server = Mock(start_server=AsyncMock())
    server_factory = Mock(return_value=server)
    monkeypatch.setattr(start_server, "load_server_config", load_server)
    monkeypatch.setattr(start_server, "build_server_services", builder)
    monkeypatch.setattr(start_server, "Server", server_factory)

    asyncio.run(
        start_server._start_server(
            arguments=_server_arguments(["-s", "server.yaml", "-d"])
        )
    )

    load_server.assert_called_once_with(
        "server.yaml", overrides={"logging.level": "DEBUG"}
    )
    assert capsys.readouterr().out == ""
    builder.assert_called_once_with(
        server_config=config.server, logging_config=config.logging, log_color=False
    )
    server_factory.assert_called_once_with(services=builder.return_value)
    server.start_server.assert_awaited_once_with()


# What `kill` and `docker stop` send. On Windows, Ctrl+Break is the closest: a process can
# only be sent that or be ended.
def test_a_termination_signal_shuts_the_server_down(tmp_path):
    config = tmp_path / "server.yaml"
    config.write_text("server: {}", encoding="utf-8")
    process = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import sys\n"
            "from consortium.cli import main\n"
            "from consortium.server import start_server\n"
            "start_server.sync_extension_dependencies = lambda arguments: None\n"
            "sys.exit(main.main(sys.argv[1:]))",
            *["server", "-s", str(config), "--host", "127.0.0.1", "--port", "0"],
            *["-db", "--disable-extensions", "all", "--log-level", "debug"],
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0,
    )
    try:
        output = ""
        for line in process.stdout:
            output += line
            if "Loaded framework extensions" in line:
                process.send_signal(
                    signal.CTRL_BREAK_EVENT if os.name == "nt" else signal.SIGTERM
                )
        process.wait(timeout=30)
    finally:
        process.kill()

    assert "Server shutdown complete" in output, output
    assert process.returncode == 0


# In a process of its own, which must end. The server itself is not needed for it.
@pytest.mark.parametrize("leftover", ["task", "thread"])
def test_work_left_after_the_shutdown_does_not_keep_the_process_going(leftover):
    process = subprocess.run(
        [
            sys.executable,
            "-c",
            "import asyncio, sys, time\n"
            "from consortium.server import start_server\n"
            "async def ignores_its_cancellation():\n"
            "    while True:\n"
            "        try:\n"
            "            await asyncio.sleep(60)\n"
            "        except asyncio.CancelledError:\n"
            "            pass\n"
            "async def serve(arguments):\n"
            "    work = (\n"
            "        ignores_its_cancellation()\n"
            "        if sys.argv[1] == 'task'\n"
            "        else asyncio.to_thread(time.sleep, 60)\n"
            "    )\n"
            "    serve.task = asyncio.create_task(work)\n"
            "    await asyncio.sleep(0.1)\n"
            "start_server._start_server = serve\n"
            "start_server._LEFTOVER_WORK_TIMEOUT_SECONDS = 0.5\n"
            "start_server.main(type('Arguments', (), {'reload': False}))\n",
            leftover,
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
    )
    assert process.returncode == 0, process.stderr
    assert "still running" in process.stderr


# In a process of its own, which would be ended early.
def test_work_that_ends_after_the_shutdown_does_not_end_the_process():
    process = subprocess.run(
        [
            sys.executable,
            "-c",
            "import asyncio, time\n"
            "from consortium.server import start_server\n"
            "async def serve(arguments):\n"
            "    await asyncio.to_thread(time.sleep, 0)\n"
            "start_server._start_server = serve\n"
            "start_server._LEFTOVER_WORK_TIMEOUT_SECONDS = 0.2\n"
            "start_server.main(type('Arguments', (), {'reload': False}))\n"
            "time.sleep(1)\n"
            "print('went on')\n",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
    )
    assert process.stdout == "went on\n", process.stderr


def test_start_server_reports_a_config_that_cannot_be_loaded(monkeypatch, capsys):
    monkeypatch.setattr(
        start_server,
        "load_server_config",
        Mock(side_effect=ServerConfigLoadError(message="Server config failed")),
    )
    builder = Mock()
    monkeypatch.setattr(start_server, "build_server_services", builder)

    asyncio.run(start_server._start_server(arguments=_server_arguments([])))

    assert capsys.readouterr().out == "Failed to start server. Server config failed\n"
    builder.assert_not_called()


def _run_with_database(database, monkeypatch, tmp_path):
    config = tmp_path / "server.yaml"
    config.write_text(
        "server:\n"
        "  local_host: 127.0.0.1\n"
        "  local_port: 0\n"
        "  disabled_extension_types: all\n"
        f"  database: {{url: 'sqlite+aiosqlite:///{database.as_posix()}'}}\n",
        encoding="utf-8",
    )
    monkeypatch.delenv("CONSORTIUM_DATABASE_URL", raising=False)
    monkeypatch.setattr(
        start_server,
        "build_server_services",
        functools.partial(
            start_server.build_server_services, server_data_directory=tmp_path
        ),
    )
    start_server.main(arguments=_server_arguments(["-s", str(config)]))


def test_the_server_exits_when_the_configured_database_cannot_be_opened(
    monkeypatch, tmp_path, capsys
):
    database = tmp_path / "missing" / "consortium.db"

    with pytest.raises(SystemExit) as exited:
        _run_with_database(database, monkeypatch, tmp_path)

    assert exited.value.code == 1
    output = capsys.readouterr().out
    assert "Failed to start server." in output
    assert database.name in output
    # It must not have started on an in-memory database, whose admin has a known password.
    assert "created user account" not in output


def test_the_server_exits_when_the_database_schema_is_incompatible(
    monkeypatch, tmp_path, capsys
):
    database = tmp_path / "old.db"
    connection = sqlite3.connect(database)
    connection.execute("CREATE TABLE user_accounts (username TEXT, password TEXT)")
    connection.close()

    with pytest.raises(SystemExit) as exited:
        _run_with_database(database, monkeypatch, tmp_path)

    assert exited.value.code == 1
    assert "Failed to start server." in capsys.readouterr().out


def test_start_server_uses_default_config_paths(monkeypatch, tmp_path):
    arguments = _server_arguments([])
    load_server = Mock(side_effect=ServerConfigLoadError(message="stop here"))
    monkeypatch.setattr(start_server, "default_server_data_directory", lambda: tmp_path)
    monkeypatch.setattr(start_server, "load_server_config", load_server)

    asyncio.run(start_server._start_server(arguments=arguments))

    load_server.assert_called_once_with(tmp_path / "server_config.yaml", overrides={})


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
            "--admin-username",
            "root",
            "--admin-password",
            "hunter2",
            "--disable-extensions",
            "plugin",
            "--disable-extensions",
            "event-hook",
            "--no-rate-limiting",
            "--session-lifetime-hours",
            "0.5",
            "--grpc",
            "--grpc-host",
            "::1",
            "--grpc-port",
            "1235",
            "--grpc-heartbeat-timeout-seconds",
            "1.5",
            "--grpc-max-payload-bytes",
            "1000",
            "--grpc-ssl-keyfile",
            "grpc-key.pem",
            "--grpc-ssl-certfile",
            "grpc-cert.pem",
            "--grpc-ssl-client-ca-file",
            "ca.pem",
            "--grpc-auth-mode",
            "token",
            "--grpc-auth-token",
            "hunter3",
            "--log-level",
            "warning",
            "--log-file",
            "server.log",
            "--log-rotation",
            "none",
            "--log-retention",
            "3",
            "--color",
            "never",
            "--log-secrets",
            "--log-traceback-variables",
        ]
    )
    load_server = Mock(side_effect=ServerConfigLoadError(message="stop here"))
    monkeypatch.setattr(start_server, "load_server_config", load_server)

    asyncio.run(start_server._start_server(arguments=arguments))

    assert load_server.call_args.kwargs["overrides"] == {
        "server.local_host": "127.0.0.1",
        "server.local_port": 1234,
        "server.remote_host_whitelist": ["10.0.0.1", "10.0.0.2"],
        "server.remote_host_blacklist": ["10.0.0.3"],
        "server.server_header": "nginx",
        "server.rate_limiting": False,
        "server.disabled_extension_types": ["plugin", "event-hook"],
        "server.ssl.keyfile": str(tmp_path / "key.pem"),
        "server.ssl.certfile": str(tmp_path / "cert.pem"),
        "server.sessions.lifetime_hours": 0.5,
        "server.grpc.enabled": True,
        "server.grpc.local_host": "::1",
        "server.grpc.local_port": 1235,
        "server.grpc.heartbeat_timeout_seconds": 1.5,
        "server.grpc.max_payload_bytes": 1000,
        "server.grpc.ssl.keyfile": str(tmp_path / "grpc-key.pem"),
        "server.grpc.ssl.certfile": str(tmp_path / "grpc-cert.pem"),
        "server.grpc.ssl.client_ca_file": str(tmp_path / "ca.pem"),
        "server.grpc.auth.mode": "token",
        "server.grpc.auth.token": "hunter3",
        "server.database.url": "sqlite+aiosqlite:///:memory:",
        "server.database.in_memory_admin.username": "root",
        "server.database.in_memory_admin.password": "hunter2",
        "logging.level": "WARNING",
        "logging.log_file": str(tmp_path / "server.log"),
        "logging.rotation": None,
        "logging.retention": 3,
        "terminal.color": "never",
        "logging.log_secrets": True,
        "logging.log_traceback_variables": True,
    }


@pytest.mark.parametrize(
    ("database", "warns"),
    [
        (None, False),
        ("sqlite+aiosqlite:///:memory:", False),
        ("postgresql+asyncpg://db/consortium", True),
    ],
)
def test_start_server_warns_about_admin_options_a_persistent_database_ignores(
    database, warns, monkeypatch, tmp_path
):
    arguments = _server_arguments(
        ["--admin-username", "root", "--admin-password", "hunter2"]
    )
    config = Mock()
    config.server.database.url = database
    server = Mock(start_server=AsyncMock())
    server_factory = Mock(return_value=server)
    monkeypatch.setattr(start_server, "default_server_data_directory", lambda: tmp_path)
    monkeypatch.setattr(start_server, "load_server_config", Mock(return_value=config))
    monkeypatch.setattr(start_server, "build_server_services", Mock())
    monkeypatch.setattr(start_server, "Server", server_factory)
    warnings: list[str] = []
    sink_id = logger.add(lambda message: warnings.append(str(message)), level="WARNING")
    try:
        asyncio.run(start_server._start_server(arguments=arguments))
    finally:
        logger.remove(sink_id)

    assert any("only apply to an in-memory database" in w for w in warnings) is warns


@pytest.mark.parametrize(
    ("flags", "expected"),
    [
        ([], {"plugin"}),
        # The password is read from standard input after the sync.
        (["--admin-password"], {"plugin"}),
        # The flag replaces the field, as the other overrides do.
        (["--disable-extensions", "agent"], {"agent"}),
        (
            ["--disable-extensions", "all"],
            {"plugin", "event-hook", "listener", "agent", "agent-handler"},
        ),
    ],
)
def test_the_dependency_sync_skips_the_disabled_extension_types(
    monkeypatch, tmp_path, flags, expected
):
    path = tmp_path / "server.yaml"
    path.write_text("server: {disabled_extension_types: [plugin]}", encoding="utf-8")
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
            arguments=_server_arguments(argv=["-s", str(tmp_path / "missing.yaml")])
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
    arguments = vars(started.call_args.kwargs["arguments"])
    assert arguments["server.database.in_memory_admin.password"] == expected


# Whichever way the flag is written, or each one would start another reloader.
@pytest.mark.parametrize("flags", [["-r"], ["--rel"], ["-rs", "config.yaml"]])
def test_a_server_that_the_reloader_runs_does_not_reload(flags, monkeypatch):
    from consortium.cli.main import run

    started = Mock()
    monkeypatch.setattr(start_server, "sync_extension_dependencies", Mock())
    monkeypatch.setattr(start_server, "main", started)

    run(argv=["server", *flags])
    assert started.call_args.kwargs["arguments"].reload
    monkeypatch.setenv(server_reloader._STARTED_BY_RELOADER, "1")
    run(argv=["server", *flags])
    assert not started.call_args.kwargs["arguments"].reload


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
