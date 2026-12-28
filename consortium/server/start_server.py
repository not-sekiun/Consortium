import argparse
import asyncio
import os
import pathlib
import signal
import sys
import threading
from typing import Any

from loguru import logger

import consortium.server.server_extension_dependency_syncer as server_extension_dependency_syncer
import consortium.server.server_reloader as server_reloader
from consortium.framework._core.logger_type import LoggerType
from consortium.framework.service_exceptions.database_service_exceptions import (
    PersistentDatabaseUnavailableError,
)
from consortium.framework.service_exceptions.logging_service_exceptions import (
    LoggingServiceError,
)
from consortium.server.database.engine import is_in_memory_sqlite_url
from consortium.server.exceptions.infrastructure_exceptions.config_exceptions import (
    ServerConfigLoadError,
)
from consortium.server.models.server_models import ServerConfigFileModel
from consortium.server.server import Server
from consortium.server.server_config import load_server_config
from consortium.server.server_services import build_server_services
from consortium.server.services.paths_service import (
    SERVER_CONFIG_FILE_NAME,
    default_server_data_directory,
)
from consortium.terminal.support import use_color
from consortium.terminal.text import escape_message

_logger = logger.bind(logger_name="Server", logger_type=LoggerType.SERVER_LOGGER)

_ADMIN_USERNAME_SETTING = "server.database.in_memory_admin.username"
_ADMIN_PASSWORD_SETTING = "server.database.in_memory_admin.password"


# How long what an extension left running has to end once the server has shut down.
_LEFTOVER_WORK_TIMEOUT_SECONDS = 5.0


# The options that override a setting are stored under the path of that setting, such as
# `server.ssl.keyfile`, and only when they are given.
def _config_overrides(arguments: argparse.Namespace) -> dict[str, Any]:
    overrides = {name: value for name, value in vars(arguments).items() if "." in name}
    # Not a string yet if it is to be read from standard input, which happens after the
    # dependency sync has loaded the config.
    if not isinstance(overrides.get(_ADMIN_PASSWORD_SETTING, ""), str):
        del overrides[_ADMIN_PASSWORD_SETTING]
    return overrides


# To the terminal, since logging may not be set up yet.
def _print_start_failure(reason: str) -> None:
    print(escape_message(f"Failed to start server. {reason}"))  # noqa: T201 - escaped


def _server_config_yaml_file(arguments: argparse.Namespace) -> pathlib.Path:
    if arguments.server_config:
        return pathlib.Path(arguments.server_config)
    return default_server_data_directory() / SERVER_CONFIG_FILE_NAME


def _load_server_config(arguments: argparse.Namespace) -> ServerConfigFileModel:
    return load_server_config(
        _server_config_yaml_file(arguments=arguments),
        overrides=_config_overrides(arguments=arguments),
    )


def sync_extension_dependencies(arguments: argparse.Namespace) -> None:
    # Runs before the command line reads anything from standard input (the admin
    # password): a sync that installs packages restarts the server with the same
    # arguments, and the restarted server has to be the one that reads it.
    try:
        config = _load_server_config(arguments=arguments)
    except ServerConfigLoadError as exc:
        _print_start_failure(reason=exc.message)
        sys.exit(1)
    asyncio.run(
        server_extension_dependency_syncer.main(
            disabled_types=config.server.extensions.disabled_types,
            color=use_color(setting=config.terminal.color),
        )
    )


# Makes the signals that `kill`, systemd and Docker (SIGTERM) and Ctrl+Break and closing the
# console on Windows (SIGBREAK) send stop the server as Ctrl+C does. By default they end
# the process at once, before the server has shut down. One that is repeated is ignored: a
# second Ctrl+C is what gives up on the shutdown.
def _stop_on_termination_signals() -> None:
    loop, task = asyncio.get_running_loop(), asyncio.current_task()

    def stop() -> None:
        if not task.cancelling():
            task.cancel()

    for name in ("SIGTERM", "SIGBREAK"):
        if hasattr(signal, name):
            signal.signal(
                getattr(signal, name),
                lambda signal_number, frame: loop.call_soon_threadsafe(stop),
            )


async def _start_server(arguments: argparse.Namespace) -> None:
    _stop_on_termination_signals()

    # The default config path comes from the paths_service module's plain values, not
    # from a `PathsService` instance: constructing the service logs, and logging is not
    # configured until the config below has been loaded (see the comment at the top of
    # paths_service.py). `build_server_services` builds the service afterwards.
    try:
        config = _load_server_config(arguments=arguments)
    except ServerConfigLoadError as exc:
        _print_start_failure(reason=exc.message)
        return

    try:
        services = build_server_services(
            server_config=config.server,
            logging_config=config.logging,
            log_color=use_color(setting=config.terminal.color),
            server_config_yaml_file=_server_config_yaml_file(arguments=arguments),
        )
    # The logging service wraps loguru's own errors, so an invalid rotation or
    # retention value arrives here as a `SinkConfigurationError` and an unopenable log
    # file path as a `SinkFileSystemError`. Both are caught through their common base so
    # a bad logging configuration still aborts with a readable message rather than
    # a traceback.
    except LoggingServiceError as exc:
        _print_start_failure(
            reason=f"The logging configuration contains invalid values: {exc}"
        )
        return

    admin_options_given = any(
        hasattr(arguments, setting)
        for setting in (_ADMIN_USERNAME_SETTING, _ADMIN_PASSWORD_SETTING)
    )
    database_url = config.server.database.url
    if (
        admin_options_given
        and database_url is not None
        and not is_in_memory_sqlite_url(url=database_url)
    ):
        _logger.warning(
            "--admin-username and --admin-password only apply to an in-memory "
            "database, so they are ignored."
        )
    await Server(services=services).start_server()


# A task that ignores its cancellation, or a thread that does not return, would keep the
# process going without end: `asyncio.run` waits for the one and the interpreter for the
# other. Neither waits for the daemon thread of this timer, which ends the process then.
def _limit_leftover_work(
    tasks: set[asyncio.Task], threads: set[threading.Thread], exit_code: int
) -> None:
    def end_process() -> None:
        leftover_work = [
            *(repr(task) for task in tasks if not task.done()),
            *(repr(thread) for thread in threads if thread.is_alive()),
        ]
        if not leftover_work:
            return
        _logger.warning(
            "Ending the process, although this was still running {:g} seconds after the "
            "server shut down: {}",
            _LEFTOVER_WORK_TIMEOUT_SECONDS,
            ", ".join(leftover_work),
        )
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(exit_code)

    if tasks or threads:
        timer = threading.Timer(_LEFTOVER_WORK_TIMEOUT_SECONDS, end_process)
        timer.daemon = True
        timer.start()


async def _run_server(arguments: argparse.Namespace) -> None:
    threads_before = set(threading.enumerate())
    exit_code = 1
    try:
        await _start_server(arguments=arguments)
        exit_code = 0
    except asyncio.CancelledError:
        # How a signal stops it.
        exit_code = 0
        raise
    finally:
        new_threads = set(threading.enumerate()) - threads_before
        _limit_leftover_work(
            tasks=asyncio.all_tasks() - {asyncio.current_task()},
            threads={thread for thread in new_threads if not thread.daemon},
            exit_code=exit_code,
        )


def main(arguments: argparse.Namespace) -> None:
    # With the reload flag, the entire server is run again (through the entry point
    # script) with all the same arguments, in a subprocess that is stopped and started
    # whenever a file changes. Not inside `asyncio.run`, which would
    # keep the first Ctrl+C from the reloader.
    if arguments.reload:
        config = _load_server_config(arguments=arguments)
        # The reloader re-runs the entry point script, so it needs the project root.
        server_reloader.main(
            consortium_root=pathlib.Path(__file__).parents[2],
            color=use_color(setting=config.terminal.color),
        )
        return
    try:
        asyncio.run(_run_server(arguments=arguments))
    except KeyboardInterrupt, asyncio.CancelledError:
        pass
    except PersistentDatabaseUnavailableError as exc:
        _print_start_failure(reason=exc.message)
        sys.exit(1)
