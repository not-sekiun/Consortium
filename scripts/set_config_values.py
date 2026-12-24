"""Sets values in a YAML config file, keeping its comments. Used by the install scripts.

    uv run --no-project --with ruamel.yaml python scripts/set_config_values.py \
        data/server/server_config.yaml server.database.url=CONSORTIUM_DB_URL

Each value is read from the named environment variable, so that a password never shows
in the process list.
"""

import os
import pathlib
import sys

from ruamel.yaml import YAML
from ruamel.yaml.scalarstring import DoubleQuotedScalarString


def main(path: str, assignments: list[str]) -> None:
    yaml = YAML()
    yaml.preserve_quotes = True
    # Never wrap a long line.
    yaml.width = sys.maxsize
    # Write null as it is in the file, instead of leaving the value blank.
    yaml.representer.add_representer(
        type(None),
        lambda representer, _: representer.represent_scalar(
            "tag:yaml.org,2002:null", "null"
        ),
    )
    config_path = pathlib.Path(path)
    config = yaml.load(config_path.read_text(encoding="utf-8"))
    for assignment in assignments:
        setting, variable = assignment.split("=")
        *sections, field = setting.split(".")
        section = config
        for name in sections:
            section = section[name]
        # Quoted, so that a password of only digits stays text.
        section[field] = DoubleQuotedScalarString(os.environ[variable])
    with open(config_path, "w", encoding="utf-8") as file:
        yaml.dump(config, file)


if __name__ == "__main__":
    main(path=sys.argv[1], assignments=sys.argv[2:])
