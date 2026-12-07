import argparse
import asyncio
import pathlib
from typing import Any

import consortium.server.server_component_dependency_syncer as server_component_dependency_syncer
import consortium.server.server_reloader as server_reloader
from consortium.server.exceptions.infrastructure_exceptions.config_exceptions import (
    LoggingConfigLoadError,
    ServerConfigLoadError,
)
from consortium.server.exceptions.service_exceptions.logging_service_exceptions import (
    LoggingServiceError,
)
from consortium.server.server import Server
from consortium.server.server_config import load_logging_config, load_server_config
from consortium.server.server_services import build_server_services
from consortium.server.services.paths_service import (
    LOGGING_CONFIG_FILE_NAME,
    SERVER_CONFIG_FILE_NAME,
    default_server_data_directory,
)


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
    }
    return {field: value for field, value in overrides.items() if value is not None}


async def _start_server(arguments: argparse.Namespace) -> None:
    await server_component_dependency_syncer.main()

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
    server_data_directory = default_server_data_directory()
    server_config_path = (
        arguments.server_config or server_data_directory / SERVER_CONFIG_FILE_NAME
    )
    logging_config_path = (
        arguments.logging_config or server_data_directory / LOGGING_CONFIG_FILE_NAME
    )

    try:
        server_config = load_server_config(
            server_config_path, overrides=_server_config_overrides(arguments=arguments)
        )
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

    server = Server(services=services)
    await server.start_server()


def main(arguments: argparse.Namespace) -> None:
    try:
        asyncio.run(_start_server(arguments=arguments))
    except KeyboardInterrupt:
        pass
