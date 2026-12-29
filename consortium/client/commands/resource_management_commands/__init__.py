from consortium.client.commands.resource_management_commands.artifact import (
    ArtifactCommand,
)
from consortium.client.commands.resource_management_commands.asset import (
    AssetCommand,
)
from consortium.client.commands.resource_management_commands.payload import (
    PayloadCommand,
)
from consortium.client.commands.resource_management_commands.stage import (
    StageCommand,
)
from consortium.client.repl_interface.base_command import BaseCommand

# Repository resources and stages are server wide, so every connected interpreter
# registers these.
RESOURCE_MANAGEMENT_COMMANDS: tuple[type[BaseCommand], ...] = (
    AssetCommand,
    ArtifactCommand,
    PayloadCommand,
    StageCommand,
)
