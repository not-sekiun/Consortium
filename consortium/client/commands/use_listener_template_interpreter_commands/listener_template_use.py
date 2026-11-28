from typing import Any

from consortium.client.commands.listeners_interpreter_commands import (
    ListenerTemplateUseCommand as ListenersInterpreterListenerTemplateUseCommand,
)
from consortium.client.models.context_models import UseListenerTemplateContext


class ListenerTemplateUseCommand(
    ListenersInterpreterListenerTemplateUseCommand[UseListenerTemplateContext]
):
    def _get_current_template(
        self,
        context: UseListenerTemplateContext,
    ) -> dict[str, Any]:
        return context.listener_template
