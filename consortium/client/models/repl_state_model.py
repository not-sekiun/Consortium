from collections import deque
from dataclasses import dataclass, field
from pathlib import Path

from prompt_toolkit.history import History, InMemoryHistory

import consortium.client.client_config as client_config
from consortium.client.models.alias_models import Alias


@dataclass
class ReplState:
    # The aliases the prompt expands.
    aliases: dict[str, Alias] = field(default_factory=dict)
    # The ones under those set at the prompt: from the client configuration, or from the
    # file last loaded with `alias load`.
    base_aliases: dict[str, Alias] = field(default_factory=dict)
    # The client configuration file that `alias load` reads again.
    config_path: Path = field(
        default_factory=lambda: client_config.CLIENT_CONFIG_YAML_FILE
    )
    resource_commands: deque[str] = field(default_factory=deque)
    # Whether the command being run was read from a resource file, not typed.
    run_from_resource_file: bool = False
    history: History = field(default_factory=InMemoryHistory)
