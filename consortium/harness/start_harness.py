import argparse
import asyncio
import functools
import pathlib
import sys
from typing import Any

from loguru import logger

from consortium.harness.config import (
    CONSORTIUM_ROOT,
    LoggingConfig,
    TerminalConfig,
    load_config,
)
from consortium.harness.engine import Engine
from consortium.harness.exceptions import HarnessError
from consortium.harness.permissions.policy import Mode, Permissions
from consortium.harness.permissions.review import reject_all
from consortium.harness.servers import Servers
from consortium.terminal.support import export_color, use_color, use_unicode
from consortium.terminal.text import escape_message, escape_text

HARNESS_CONFIG_YAML_FILE = CONSORTIUM_ROOT / "data" / "harness" / "harness_config.yaml"


# What goes wrong before or without the UI.
def _print_problem(text: str) -> None:
    print(escape_message(text), file=sys.stderr)  # noqa: T201 - escaped


def main(arguments: argparse.Namespace) -> int:
    if sys.platform == "win32" and hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    config_path = (
        HARNESS_CONFIG_YAML_FILE
        if arguments.harness_config is None
        else pathlib.Path(arguments.harness_config)
    )
    # The options that override a setting are stored under the path of that setting,
    # such as `llm.model`, and only when they are given.
    overrides = {name: value for name, value in vars(arguments).items() if "." in name}
    try:
        config = load_config(config_path=config_path, overrides=overrides)
    except HarnessError:
        # The config is loaded again to run, which reports what is wrong with it.
        mode = Mode.ASK_RISKY
        terminal_config = TerminalConfig()
    else:
        mode = config.permissions.mode
        terminal_config = config.terminal
        _configure_logging(config=config.logging)
        if arguments.server is not None and arguments.server not in config.servers:
            _print_problem(
                text=f"error: no server is named {arguments.server!r}. "
                f"Known servers: {', '.join(config.servers) or 'none'}."
            )
            return 2

    # The bypass flag comes from the command line only, never from a file.
    permissions = Permissions(mode, bypass=arguments.dangerously_skip_permissions)
    if arguments.prompt is None:
        return _run_interactive(
            config_path=config_path,
            permissions=permissions,
            overrides=overrides,
            server=arguments.server,
            terminal_config=terminal_config,
        )
    return _run_once(
        config_path=config_path,
        prompt=arguments.prompt,
        permissions=permissions,
        overrides=overrides,
        server=arguments.server,
    )


# To a file only: the terminal belongs to the UI, or to the reply with --prompt.
def _configure_logging(config: LoggingConfig) -> None:
    logger.remove()
    # What is logged can come from an agent or another operator, such as an agent's name.
    logger.configure(
        patcher=lambda record: record.update(message=escape_message(record["message"]))
    )
    if config.log_file is None:
        return
    # The requests to the Consortium servers, which are not logged by default.
    logger.enable("consortium.api")
    logger.add(
        sink=config.log_file,
        level=config.level,
        rotation=config.rotation,
        retention=config.retention,
        # Tracebacks without the values of variables, which can be passwords.
        diagnose=False,
    )


def _run_interactive(
    config_path: pathlib.Path,
    permissions: Permissions,
    overrides: dict[str, Any],
    server: str | None,
    terminal_config: TerminalConfig,
) -> int:
    # prompt_toolkit fails with a traceback when either end is not a terminal (piped,
    # redirected, or in CI), each platform in its own way.
    if not _has_terminal():
        _print_problem(
            text="error: the interactive harness needs a terminal. Use --prompt to send "
            "one prompt without it."
        )
        return 2

    # Imported here so the one-shot path does not load prompt_toolkit or LangGraph.
    from consortium.harness.ui.harness_ui import HarnessUI
    from consortium.harness.ui.terminal import detect_terminal

    color = use_color(setting=terminal_config.color)
    export_color(color=color)
    try:
        ui = HarnessUI(
            config_path=config_path,
            terminal=detect_terminal(
                color=color, unicode=use_unicode(setting=terminal_config.symbols)
            ),
            engine_factory=functools.partial(Engine, overrides=overrides),
            permissions=permissions,
            overrides=overrides,
            server=server,
        )
        asyncio.run(ui.run())
    except KeyboardInterrupt:
        # Ctrl-C while the harness starts or shuts down. At the prompt it clears the
        # line, and while a line is handled it cancels only that.
        return 130
    return 0


def _has_terminal() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


# Nobody is there to approve a call: one that needs approval is rejected.
def _run_once(
    config_path: pathlib.Path,
    prompt: str,
    permissions: Permissions,
    overrides: dict[str, Any],
    server: str | None,
) -> int:
    try:
        response = asyncio.run(
            _run_once_async(
                config_path=config_path,
                prompt=prompt,
                permissions=permissions,
                overrides=overrides,
                server=server,
            )
        )
    except HarnessError as exc:
        _print_problem(text=f"error: {exc}")
        return 2
    print(escape_text(response.replace("\r\n", "\n")))  # noqa: T201 - escaped
    return 0


async def _run_once_async(
    config_path: pathlib.Path,
    prompt: str,
    permissions: Permissions,
    overrides: dict[str, Any],
    server: str | None,
) -> str:
    configs = load_config(config_path=config_path, overrides=overrides).servers
    servers = Servers(configs=configs)
    if configs:
        servers.open(name=server or next(iter(configs)))
    engine: Engine | None = None
    try:
        engine = Engine(
            config_path=config_path,
            permissions=permissions,
            servers=servers,
            overrides=overrides,
        )
        return await engine.arun(prompt=prompt, reviewer=reject_all)
    finally:
        try:
            if engine is not None:
                await engine.close()
        finally:
            for problem in await servers.close():
                _print_problem(text=f"warning: {problem}")
