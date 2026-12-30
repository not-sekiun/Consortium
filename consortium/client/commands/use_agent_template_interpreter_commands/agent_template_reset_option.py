from consortium.client.commands.base_commands import BaseTemplateResetOptionCommand
from consortium.client.models.context_models import UseAgentTemplateContext
from consortium.client.models.template_models import TemplateInUse


class AgentTemplateResetOptionCommand(
    BaseTemplateResetOptionCommand[UseAgentTemplateContext]
):
    description = "Reset the current agent template's options to their default values"
    group = "Agent Template Management Commands"
    template_kind = "agent template"

    def _get_template(self, context: UseAgentTemplateContext) -> TemplateInUse:
        return context.agent_template
