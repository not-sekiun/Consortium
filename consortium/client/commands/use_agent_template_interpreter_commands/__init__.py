from consortium.client.commands.use_agent_template_interpreter_commands.agent_template import (
    AgentTemplateCommand,
)
from consortium.client.commands.use_agent_template_interpreter_commands.agent_template_option import (
    AgentTemplateOptionCommand,
)
from consortium.client.commands.use_agent_template_interpreter_commands.agent_template_reset_option import (
    AgentTemplateResetOptionCommand,
)
from consortium.client.commands.use_agent_template_interpreter_commands.agent_template_set_option import (
    AgentTemplateSetOptionCommand,
)
from consortium.client.commands.use_agent_template_interpreter_commands.agent_template_undo_option import (
    AgentTemplateUndoOptionCommand,
)
from consortium.client.commands.use_agent_template_interpreter_commands.agent_template_unset_option import (
    AgentTemplateUnsetOptionCommand,
)
from consortium.client.commands.use_agent_template_interpreter_commands.agent_template_use import (
    AgentTemplateUseCommand,
)
from consortium.client.commands.use_agent_template_interpreter_commands.generator_create import (
    GeneratorCreateCommand,
)
from consortium.client.repl_interface.base_command import BaseCommand

USE_AGENT_TEMPLATE_INTERPRETER_COMMANDS: tuple[type[BaseCommand], ...] = (
    GeneratorCreateCommand,
    AgentTemplateCommand,
    AgentTemplateOptionCommand,
    AgentTemplateResetOptionCommand,
    AgentTemplateSetOptionCommand,
    AgentTemplateUndoOptionCommand,
    AgentTemplateUnsetOptionCommand,
    AgentTemplateUseCommand,
)
