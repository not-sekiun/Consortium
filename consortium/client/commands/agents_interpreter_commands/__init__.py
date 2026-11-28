from consortium.client.commands.agents_interpreter_commands.agent_delete import (
    AgentDeleteCommand,
)
from consortium.client.commands.agents_interpreter_commands.agent_describe import (
    AgentDescribeCommand,
)
from consortium.client.commands.agents_interpreter_commands.agent_info import (
    AgentInfoCommand,
)
from consortium.client.commands.agents_interpreter_commands.agent_interact import (
    AgentInteractCommand,
)
from consortium.client.commands.agents_interpreter_commands.agent_list import (
    AgentListCommand,
)
from consortium.client.commands.agents_interpreter_commands.agent_rename import (
    AgentRenameCommand,
)
from consortium.client.commands.agents_interpreter_commands.agent_task import (
    TaskCommand,
)
from consortium.client.repl_interface.base_command import BaseCommand

AGENTS_INTERPRETER_COMMANDS: tuple[type[BaseCommand], ...] = (
    AgentInfoCommand,
    AgentInteractCommand,
    AgentListCommand,
    TaskCommand,
    AgentDescribeCommand,
    AgentRenameCommand,
    AgentDeleteCommand,
)
