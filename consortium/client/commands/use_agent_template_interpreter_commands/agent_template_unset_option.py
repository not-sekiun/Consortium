from typing import Any

from consortium.client.commands.base_commands import BaseTemplateUnsetOptionCommand
from consortium.client.models.context_models import UseAgentTemplateContext


class AgentTemplateUnsetOptionCommand(
    BaseTemplateUnsetOptionCommand[UseAgentTemplateContext]
):
    description = "Unset the current agent template's option to an empty value"
    group = "Agent Template Management Commands"
    template_kind = "agent template"

    def _get_template(self, context: UseAgentTemplateContext) -> dict[str, Any]:
        return context.agent_template
