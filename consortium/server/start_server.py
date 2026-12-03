import argparse
import asyncio
import json
import pathlib

from pydantic import ValidationError

import consortium.server.server_component_dependency_syncer as server_component_dependency_syncer
import consortium.server.server_reloader as server_reloader
from consortium.server.database.engine import initialize_database
from consortium.server.exceptions.service_exceptions.logging_service_exceptions import (
    LoggingServiceError,
)
from consortium.server.models.logging_models import LoggingConfigModel
from consortium.server.models.server_models import ServerConfigModel
from consortium.server.server import Server
from consortium.server.server_services import build_server_services
from consortium.server.services.logging_service import LoggingService
from consortium.server.services.paths_service import PathsService
from consortium.server.utils import format_validation_error


async def _start_server(arguments: argparse.Namespace) -> None:
    await server_component_dependency_syncer.main()

    # Resolve necessary file and directory paths first. We dont do this through the
    # `PathsService` because that service depends on the logging service being
    # initialized first, which we are doing here.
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

    # Configure server from configuration file.
    if arguments.server_config is None:
        # Use relative pathing from the module to allow directory independent
        # invocation.
        server_config_filepath = (
            consortium_root / "data" / "server" / "server_config.json"
        )
    else:
        server_config_filepath = arguments.server_config

    try:
        with open(server_config_filepath) as file:
            json_data = json.load(file)
        server_config = ServerConfigModel(
            local_host=json_data.get("local_host", "0.0.0.0"),
            local_port=json_data.get("local_port", 9999),
            remote_host_whitelist=json_data.get("remote_host_whitelist", []),
            remote_host_blacklist=json_data.get("remote_host_blacklist", []),
            server_header=json_data.get("server_header", None),
            ssl_keyfile=json_data.get("ssl_keyfile", None),
            ssl_certfile=json_data.get("ssl_certfile", None),
            database=json_data.get("database", None),
        )
    except FileNotFoundError:
        print(
            f"Failed to start server. Could not find the server configuration file at "
            f"the provided file path '{server_config_filepath}'.",
        )
        return
    except PermissionError:
        print(
            "Failed to start server. Permission denied when attempting to read the "
            f"server configuration file at '{server_config_filepath}'.",
        )
        return
    except ValidationError as exc:
        print(
            f"Failed to start server. The provided server configuration file "
            f"'{server_config_filepath}' does not adhere to the expected server "
            f"configuration JSON file schema:\n{format_validation_error(exc)}",
        )
        return

    # Configure logging from configuration file.
    if arguments.logging_config is None:
        logging_config_filepath = (
            consortium_root / "data" / "server" / "logging_config.json"
        )
    else:
        logging_config_filepath = arguments.logging_config

    try:
        with open(logging_config_filepath) as file:
            json_data = json.load(file)
        logging_config = LoggingConfigModel(
            level="DEBUG" if arguments.debug else json_data.get("level", "INFO"),
            log_file=json_data.get("log_file"),
            rotation=json_data.get("rotation", None),
            retention=json_data.get("retention", 1),
            colorize=json_data.get("colorize", True),
            log_secrets=json_data.get("log_secrets", False),
        )
    except FileNotFoundError:
        print(
            f"Failed to start server. Could not find the logging configuration file at "
            f"the provided file path '{logging_config_filepath}'.",
        )
        return
    except PermissionError:
        print(
            "Failed to start server. Permission denied when attempting to read the "
            f"logging configuration file at '{logging_config_filepath}'.",
        )
        return
    except ValidationError as exc:
        print(
            f"Failed to start server. The provided logging configuration file "
            f"'{logging_config_filepath}' does not adhere to the expected logging "
            f"configuration file JSON schema:\n{format_validation_error(exc)}",
        )
        return

    if logging_config.log_file is not None:
        path = pathlib.Path(logging_config.log_file)
        if not path.is_absolute():
            logging_config.log_file = str(consortium_root / path)

    # Resolve the SSL key and certificate paths. Relative paths are interpreted
    # relative to the project root so that the configuration is independent of the
    # directory the server is invoked from.
    if server_config.ssl_keyfile is not None:
        path = pathlib.Path(server_config.ssl_keyfile)
        if not path.is_absolute():
            server_config.ssl_keyfile = str(consortium_root / path)

    if server_config.ssl_certfile is not None:
        path = pathlib.Path(server_config.ssl_certfile)
        if not path.is_absolute():
            server_config.ssl_certfile = str(consortium_root / path)

    logging_service = LoggingService()
    try:
        logging_service.configure_default_logging(logging_config=logging_config)
    # The logging service wraps loguru's own errors, so an invalid rotation or
    # retention value arrives here as a `SinkConfigurationError` and an unopenable log
    # file path as a `SinkFileSystemError`. Both are caught through their common base so
    # a bad logging configuration file still aborts with a readable message rather than
    # a traceback.
    except LoggingServiceError as exc:
        print(
            f"Failed to start server. The provided logging configuration file "
            f"'{logging_config_filepath}' contains invalid values: {exc}",
        )
        return

    paths_service = PathsService()
    database_engine = await initialize_database(
        connection_string=server_config.database,
        default_user_accounts_file=paths_service.user_accounts_json_file,
    )
    services = build_server_services(
        logging_service=logging_service,
        paths_service=paths_service,
        database_engine=database_engine,
    )
    server = Server(server_config=server_config, services=services)
    try:
        await server.start_server()
    finally:
        await database_engine.dispose()


def main(arguments: argparse.Namespace) -> None:
    try:
        asyncio.run(_start_server(arguments=arguments))
    except KeyboardInterrupt:
        pass
