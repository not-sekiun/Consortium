import argparse
import asyncio
import pathlib
import sys

from consortium.api.exceptions import ConsortiumAPIError
from consortium.harness.config import load_config
from consortium.harness.engine import Engine
from consortium.harness.exceptions import HarnessError
from consortium.harness.permissions.policy import Mode, Permissions
from consortium.harness.permissions.review import reject_all
from consortium.harness.session import ServerSession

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
        _permission_mode(arguments.permission_mode, config_path),
        bypass=arguments.dangerously_skip_permissions,
    )
    if arguments.prompt is None:
        return _run_interactive(config_path=config_path, permissions=permissions)
    return _run_once(
        config_path=config_path, prompt=arguments.prompt, permissions=permissions
    )


def _permission_mode(flag: str | None, config_path: pathlib.Path) -> Mode:
    """The mode from `--permission-mode`, else from the config, else the default."""
    if flag is not None:
        return Mode(flag)
    try:
        return load_config(config_path).permissions.mode
    except HarnessError:
        # The engine reads the config again and reports what is wrong with it.
        return Mode.ASK_RISKY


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
        response = asyncio.run(
            _run_once_async(
                config_path=config_path,
                prompt=prompt,
                permissions=permissions,
            )
        )
    except HarnessError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(response)
    return 0


async def _run_once_async(
    config_path: pathlib.Path, prompt: str, permissions: Permissions
) -> str:
    config = load_config(config_path)
    if config.server is None:
        engine = Engine(
            config_path=config_path,
            permissions=permissions,
            session=None,
        )
        return await engine.arun(prompt=prompt, reviewer=reject_all)
    session = ServerSession(server=config.server)
    try:
        engine = Engine(
            config_path=config_path,
            permissions=permissions,
            session=session,
        )
        return await engine.arun(prompt=prompt, reviewer=reject_all)
    finally:
        try:
            await session.close()
        except ConsortiumAPIError as exc:
            print(
                f"warning: could not log out of the server cleanly: {exc}",
                file=sys.stderr,
            )
