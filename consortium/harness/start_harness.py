import argparse
import asyncio
import pathlib
import sys

from consortium.harness.engine import Engine
from consortium.harness.exceptions import HarnessError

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
    if arguments.prompt is None:
        return _run_interactive(config_path=config_path)
    return _run_once(config_path=config_path, prompt=arguments.prompt)


def _run_interactive(config_path: pathlib.Path) -> int:
    # Imported here so the one-shot path does not load prompt_toolkit or LangGraph.
    from consortium.harness.ui import HarnessUI

    try:
        asyncio.run(HarnessUI(config_path=config_path).run())
    except KeyboardInterrupt:
        # Ctrl-C while a model or server request is running.
        return 130
    return 0


def _run_once(config_path: pathlib.Path, prompt: str) -> int:
    try:
        engine = Engine(config_path=config_path)
        response = engine.run(prompt=prompt)
    except HarnessError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(response)
    return 0
