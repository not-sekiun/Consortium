from consortium.client.commands.interact_agent_interpreter_commands.agent_describe import (
    AgentDescribeCommand,
)
from consortium.client.commands.interact_agent_interpreter_commands.agent_info import (
    AgentInfoCommand,
)
from consortium.client.commands.interact_agent_interpreter_commands.agent_rename import (
    AgentRenameCommand,
)
from consortium.client.commands.interact_agent_interpreter_commands.agent_task import (
    TaskCommand,
)
from consortium.client.repl_interface.base_command import BaseCommand

INTERACT_AGENT_INTERPRETER_COMMANDS: tuple[type[BaseCommand], ...] = (
    AgentInfoCommand,
    TaskCommand,
    AgentDescribeCommand,
    AgentRenameCommand,
)
