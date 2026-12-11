import argparse
import asyncio
import pathlib
import sys

from consortium.harness.engine import Engine
from consortium.harness.exceptions import HarnessError
from consortium.harness.permissions.policy import Mode, Permissions

CONSORTIUM_ROOT = pathlib.Path(__file__).parents[2]
HARNESS_CONFIG_YAML_FILE = CONSORTIUM_ROOT / "data" / "harness" / "harness_config.yaml"


def main(arguments: argparse.Namespace) -> int:
    if sys.platform == "win32" and hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    config_path = (
        HARNESS_CONFIG_YAML_FILE
        if arguments.harness_config is None
        else pathlib.Path(arguments.harness_config)
    )
    # The bypass flag comes from the command line only, never from a file.
    permissions = Permissions(
        Mode(arguments.permission_mode),
        bypass=arguments.dangerously_skip_permissions,
    )
    if arguments.prompt is None:
        return _run_interactive(config_path=config_path, permissions=permissions)
    return _run_once(
        config_path=config_path, prompt=arguments.prompt, permissions=permissions
    )


def _run_interactive(config_path: pathlib.Path, permissions: Permissions) -> int:
    # prompt_toolkit fails with a traceback when either end is not a terminal (piped,
    # redirected, or in CI), each platform in its own way.
    if not _has_terminal():
        print(
            "error: the interactive harness needs a terminal. Use --prompt to send "
            "one prompt without it.",
            file=sys.stderr,
        )
        return 2

    # Imported here so the one-shot path does not load prompt_toolkit or LangGraph.
    from consortium.harness.ui import HarnessUI

    try:
        asyncio.run(HarnessUI(config_path=config_path, permissions=permissions).run())
    except KeyboardInterrupt:
        # Ctrl-C while the harness starts or shuts down. At the prompt it clears the
        # line, and while a line is handled it cancels only that.
        return 130
    return 0


def _has_terminal() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


# Nobody is there to approve a call: one that needs approval is rejected.
def _run_once(config_path: pathlib.Path, prompt: str, permissions: Permissions) -> int:
    try:
        engine = Engine(config_path=config_path, permissions=permissions)
        response = engine.run(prompt=prompt)
    except HarnessError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(response)
    return 0
