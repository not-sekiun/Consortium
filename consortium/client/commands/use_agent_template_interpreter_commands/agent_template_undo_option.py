from consortium.client.commands.base_commands import BaseTemplateUndoOptionCommand
from consortium.client.models.context_models import UseAgentTemplateContext
from consortium.client.models.template_models import TemplateInUse


class AgentTemplateUndoOptionCommand(
    BaseTemplateUndoOptionCommand[UseAgentTemplateContext]
):
    description = "Undo the last change to the current agent template's options"
    group = "Agent Template Management Commands"

    def _get_template(self, context: UseAgentTemplateContext) -> TemplateInUse:
        return context.agent_template
