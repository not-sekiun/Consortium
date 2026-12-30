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
    async def _resolve_template_id(
        self,
        parsed_args: Namespace,
        context: UseAgentTemplateContext,
    ) -> str | None:
        if parsed_args.agent_template_id is None:
            return str(context.agent_template.template_id)
        return await super()._resolve_template_id(
            parsed_args=parsed_args,
            context=context,
        )
