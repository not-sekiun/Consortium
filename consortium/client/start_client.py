import argparse
import asyncio
import pathlib
import sys

from loguru import logger

from consortium.client.client import Client
from consortium.client.client_config import (
    CLIENT_CONFIG_YAML_FILE,
    get_client_release,
    load_client_config,
    select_startup_server,
)
from consortium.client.exceptions.config_exceptions import ConfigLoadError
from consortium.client.models.client_models import ServerConfig
from consortium.client.ui.console import console
from consortium.client.ui.messages import print_error, print_info
from consortium.client.utils.logging_utils import log_formatter
from consortium.terminal.support import export_color, use_color
from consortium.terminal.text import escape_message


# Returns the exit code of the process.
async def _start_client(arguments: argparse.Namespace) -> int:
    config_path = (
        CLIENT_CONFIG_YAML_FILE
        if arguments.client_config is None
        else pathlib.Path(arguments.client_config)
    )
    # The options that override a setting are stored under the path of that setting,
    # such as `logging.level`, and only when they are given.
    overrides = {name: value for name, value in vars(arguments).items() if "." in name}
    # Those for the server to log in to have the name of the detail, such as `username`.
    server_details = {
        name: value
        for name, value in vars(arguments).items()
        if name in ServerConfig.model_fields
    }
    try:
        config = load_client_config(path=config_path, overrides=overrides)
        startup_server = select_startup_server(
            servers=config.servers, name=arguments.server, details=server_details
        )
        get_client_release()
    except ConfigLoadError as exc:
        print_error(f"Failed to start client. {exc}")
        return 2
    logging_config = config.logging

    color = use_color(setting=config.terminal.color)
    export_color(color=color)
    console.configure(color=color, symbols=config.terminal.symbols)

    logger.remove()  # Remove all default loggers
    # What is logged can come from an agent or another operator, such as an agent's name.
    logger.configure(
        patcher=lambda record: record.update(message=escape_message(record["message"]))
    )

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
        colorize=color,
        level=logging_config.level,
        diagnose=logging_config.log_traceback_variables,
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
            diagnose=logging_config.log_traceback_variables,
        )

    if logging_config.log_traceback_variables:
        logger.warning(
            "log_traceback_variables is enabled: tracebacks will show the values of "
            "variables, which can include passwords. Use for local debugging only."
        )

    # consortium.api is silent by default; the client wants its transport logs.
    logger.enable("consortium.api")

    # The single place unhandled client errors are reported; interpreters re-raise.
    try:
        await Client(
            config=config, config_path=config_path, startup_server=startup_server
        ).run()
    except Exception as exc:
        print_error("Unhandled exception occurred", exc=exc)
        console.print_exception(show_locals=False)
        print_info("Exiting...")
        return 1
    return 0


def main(arguments: argparse.Namespace) -> int:
    return asyncio.run(_start_client(arguments))
