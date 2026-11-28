from typing import Any

from consortium.client.commands.generators_interpreter_commands import (
    AgentTemplateUseCommand as GeneratorsInterpreterAgentTemplateUseCommand,
)
from consortium.client.models.context_models import UseAgentTemplateContext


class AgentTemplateUseCommand(
    GeneratorsInterpreterAgentTemplateUseCommand[UseAgentTemplateContext]
):
    def _get_current_template(
        self,
        context: UseAgentTemplateContext,
    ) -> dict[str, Any]:
        return context.agent_template
