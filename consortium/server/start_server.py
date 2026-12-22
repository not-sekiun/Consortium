import argparse
import asyncio
import pathlib
import sys
from typing import Any

from loguru import logger
from pydantic import SecretStr

import consortium.server.server_extension_dependency_syncer as server_extension_dependency_syncer
import consortium.server.server_reloader as server_reloader
from consortium.server.database.engine import is_in_memory_sqlite_url
from consortium.server.exceptions.infrastructure_exceptions.config_exceptions import (
    LoggingConfigLoadError,
    ServerConfigLoadError,
)
from consortium.server.exceptions.service_exceptions.logging_service_exceptions import (
    LoggingServiceError,
)
from consortium.server.models.logging_models import LoggerType
from consortium.server.models.server_models import ServerConfigModel
from consortium.server.server import Server
from consortium.server.server_config import load_logging_config, load_server_config
from consortium.server.server_services import build_server_services
from consortium.server.services.paths_service import (
    LOGGING_CONFIG_FILE_NAME,
    SERVER_CONFIG_FILE_NAME,
    default_server_data_directory,
)

# The account created in an in-memory database unless the command line names another.
IN_MEMORY_ADMIN_USERNAME = "admin"
IN_MEMORY_ADMIN_PASSWORD = "admin"

_logger = logger.bind(logger_name="Server", logger_type=LoggerType.SERVER_LOGGER)


def _server_config_overrides(arguments: argparse.Namespace) -> dict[str, Any]:
    # Paths given on the command line are relative to the working directory, while
    # relative paths in the config file are relative to the project root.
    overrides = {
        "local_host": arguments.host,
        "local_port": arguments.port,
        "remote_host_whitelist": arguments.whitelist,
        "remote_host_blacklist": arguments.blacklist,
        "server_header": arguments.server_header,
        "ssl_keyfile": arguments.ssl_keyfile
        and str(pathlib.Path(arguments.ssl_keyfile).resolve()),
        "ssl_certfile": arguments.ssl_certfile
        and str(pathlib.Path(arguments.ssl_certfile).resolve()),
        "database": arguments.database,
        "disabled_extension_types": arguments.disable_extensions,
    }
    return {field: value for field, value in overrides.items() if value is not None}


def _load_server_config(arguments: argparse.Namespace) -> ServerConfigModel:
    return load_server_config(
        arguments.server_config
        or default_server_data_directory() / SERVER_CONFIG_FILE_NAME,
        overrides=_server_config_overrides(arguments=arguments),
    )


def sync_extension_dependencies(arguments: argparse.Namespace) -> None:
    # Runs before the command line reads anything from standard input (the admin
    # password): a sync that installs packages restarts the server with the same
    # arguments, and the restarted server has to be the one that reads it.
    try:
        server_config = _load_server_config(arguments=arguments)
    except ServerConfigLoadError as exc:
        print(f"Failed to start server. {exc.message}")
        sys.exit(1)
    asyncio.run(
        server_extension_dependency_syncer.main(
            disabled_types=server_config.disabled_extension_types
        )
    )


async def _start_server(arguments: argparse.Namespace) -> None:
    # The reloader re-runs the entry point script, so it needs the project root.
    consortium_root = pathlib.Path(__file__).parents[2]

    # First thing we check is if reloading is enabled. If the reload flag is set, we
    # essentially just run the entire server again (through the entry point script)
    # with all the same arguments as before just without the reload flag (otherwise
    # this exact same behaviour would be called again recursively). The server this
    # time is run in a subprocess that is terminated and started whenever file changes
    # are detected.
    if arguments.reload:
        server_reloader.main(consortium_root=consortium_root)
        return

    # Default config paths come from the paths_service module's plain values, not from
    # a `PathsService` instance: constructing the service logs, and logging is not
    # configured until the logging config below has been loaded (see the comment at the
    # top of paths_service.py). `build_server_services` builds the service afterwards.
    logging_config_path = (
        arguments.logging_config
        or default_server_data_directory() / LOGGING_CONFIG_FILE_NAME
    )

    try:
        server_config = _load_server_config(arguments=arguments)
        logging_config = load_logging_config(logging_config_path, debug=arguments.debug)
    except (ServerConfigLoadError, LoggingConfigLoadError) as exc:
        print(f"Failed to start server. {exc.message}")
        return

    try:
        services = build_server_services(
            server_config=server_config,
            logging_config=logging_config,
        )
    # The logging service wraps loguru's own errors, so an invalid rotation or
    # retention value arrives here as a `SinkConfigurationError` and an unopenable log
    # file path as a `SinkFileSystemError`. Both are caught through their common base so
    # a bad logging configuration file still aborts with a readable message rather than
    # a traceback.
    except LoggingServiceError as exc:
        print(
            f"Failed to start server. The provided logging configuration file "
            f"'{logging_config_path}' "
            f"contains invalid values: {exc}",
        )
        return

    admin_options_given = (
        arguments.admin_username is not None or arguments.admin_password is not None
    )
    if (
        admin_options_given
        and server_config.database is not None
        and not is_in_memory_sqlite_url(url=server_config.database)
    ):
        _logger.warning(
            "--admin-username and --admin-password only apply to an in-memory "
            "database, so they are ignored unless the configured database cannot be "
            "used and the server falls back to one."
        )
    server = Server(
        services=services,
        in_memory_admin_username=arguments.admin_username or IN_MEMORY_ADMIN_USERNAME,
        in_memory_admin_password=SecretStr(
            arguments.admin_password or IN_MEMORY_ADMIN_PASSWORD
        ),
    )
    await server.start_server()


def main(arguments: argparse.Namespace) -> None:
    try:
        asyncio.run(_start_server(arguments=arguments))
    except KeyboardInterrupt:
        pass
