import argparse
import asyncio
import pathlib
import sys
from typing import Any

from loguru import logger

from consortium.client.client import Client
from consortium.client.client_config import (
    CONSORTIUM_ROOT,
    get_client_release,
    load_client_config,
    load_client_logging_config,
)
from consortium.client.exceptions.config_exceptions import ConfigLoadError
from consortium.client.utils.logging_utils import log_formatter
from consortium.client.utils.printer_utils import console, print_error, print_info


def _client_config_overrides(arguments: argparse.Namespace) -> dict[str, Any]:
    overrides = {
        "username": arguments.username,
        "password": arguments.password,
        "remote_host": arguments.host,
        "remote_port": arguments.port,
        "use_tls": arguments.tls,
        "tls_ca_file": arguments.tls_ca_file,
    }
    return {field: value for field, value in overrides.items() if value is not None}


async def _start_client(arguments: argparse.Namespace) -> None:
    try:
        client_config = load_client_config(
            arguments.client_config,
            overrides=_client_config_overrides(arguments=arguments),
        )
        logging_config = load_client_logging_config(
            arguments.logging_config, debug=arguments.debug
        )
        get_client_release()
    except ConfigLoadError as exc:
        print(f"Failed to start client. {exc}")
        return

    if logging_config.log_file is not None:
        path = pathlib.Path(logging_config.log_file)
        if not path.is_absolute():
            logging_config.log_file = str(CONSORTIUM_ROOT / path)

    logger.remove()  # Remove all default loggers

    # Set display colors per log level
    logger.level("TRACE", color="<bold><cyan>")
    logger.level("DEBUG", color="<bold><green>")
    logger.level("INFO", color="<bold><blue>")
    logger.level("WARNING", color="<bold><yellow>")
    logger.level("ERROR", color="<bold><red>")
    logger.level("CRITICAL", color="<white><RED><bold>")
    logger.level("SUCCESS", color="<bold><green>")

    # Add default stdout logging
    logger.add(
        sys.stdout,
        format=log_formatter,
        colorize=logging_config.colorize,
        level=logging_config.level,
    )

    # Add default file based logging if specified
    if logging_config.log_file is not None:
        logger.add(
            sink=logging_config.log_file,
            level=logging_config.level,
            format=log_formatter,
            rotation=logging_config.rotation,
            retention=logging_config.retention,
            colorize=False,
        )

    # consortium.api is silent by default; the client wants its transport logs.
    logger.enable("consortium.api")

    # The single place unhandled client errors are reported; interpreters re-raise.
    try:
        await Client(client_config=client_config).run()
    except Exception as exc:
        print_error("Unhandled exception occurred", exc=exc)
        console.print_exception(show_locals=False)
        print_info("Exiting...")
        sys.exit(1)


def main(arguments: argparse.Namespace) -> None:
    asyncio.run(_start_client(arguments))
