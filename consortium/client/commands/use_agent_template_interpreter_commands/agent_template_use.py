from consortium.client.commands.generators_interpreter_commands import (
    AgentTemplateUseCommand as GeneratorsInterpreterAgentTemplateUseCommand,
)
from consortium.client.models.context_models import UseAgentTemplateContext
from consortium.client.models.template_models import TemplateInUse


class AgentTemplateUseCommand(
    GeneratorsInterpreterAgentTemplateUseCommand[UseAgentTemplateContext]
):
    def _get_current_template(
        self,
        context: UseAgentTemplateContext,
    ) -> TemplateInUse:
        return context.agent_template
