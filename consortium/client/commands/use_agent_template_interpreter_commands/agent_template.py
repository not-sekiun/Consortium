from argparse import Namespace

from consortium.client.commands.generators_interpreter_commands import (
    AgentTemplateCommand as GeneratorsInterpreterAgentTemplateCommand,
)
from consortium.client.models.context_models import UseAgentTemplateContext


class AgentTemplateCommand(
    GeneratorsInterpreterAgentTemplateCommand[UseAgentTemplateContext]
):
    epilog = GeneratorsInterpreterAgentTemplateCommand._SCOPED_EPILOG
    template_id_nargs = "?"
    use_current_template = True

    # Always retrieve template info from the server rather than cached state because
    # options may have changed.
    def _resolve_template_id(
        self,
        parsed_args: Namespace,
        context: UseAgentTemplateContext,
    ) -> str:
        if parsed_args.agent_template_id is not None:
            return parsed_args.agent_template_id
        return context.agent_template["agent_template_id"]
