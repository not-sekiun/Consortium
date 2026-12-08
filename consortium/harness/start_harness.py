import argparse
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
    try:
        engine = Engine(config_path=config_path)
        response = engine.run(prompt=arguments.prompt)
    except HarnessError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(response)
    return 0
