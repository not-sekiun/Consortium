from collections import deque
from dataclasses import dataclass, field

from prompt_toolkit.history import History, InMemoryHistory

from consortium.client.models.alias_models import Alias


@dataclass
class ReplState:
    aliases: dict[str, Alias] = field(default_factory=dict)
    resource_commands: deque[str] = field(default_factory=deque)
    history: History = field(default_factory=InMemoryHistory)
