from consortium.client.commands.base_commands import BaseTemplateSetOptionCommand
from consortium.client.models.context_models import UseAgentTemplateContext
from consortium.client.models.template_models import TemplateInUse


class AgentTemplateSetOptionCommand(
    BaseTemplateSetOptionCommand[UseAgentTemplateContext]
):
    description = "Set the current agent template's option to a specific value"
    group = "Agent Template Management Commands"
    template_kind = "agent template"
    template_article = "an"

    def _get_template(self, context: UseAgentTemplateContext) -> TemplateInUse:
        return context.agent_template
