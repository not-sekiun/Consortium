from typing import Any

from consortium.client.commands.base_commands import BaseTemplateResetOptionCommand
from consortium.client.models.context_models import UseAgentTemplateContext


class AgentTemplateResetOptionCommand(
    BaseTemplateResetOptionCommand[UseAgentTemplateContext]
):
    description = "Reset the current agent template's option to its default value"
    group = "Agent Template Management Commands"
    template_kind = "agent template"

    def _get_template(self, context: UseAgentTemplateContext) -> dict[str, Any]:
        return context.agent_template
