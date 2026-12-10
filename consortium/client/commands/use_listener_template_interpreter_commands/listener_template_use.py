from consortium.client.commands.listeners_interpreter_commands import (
    ListenerTemplateUseCommand as ListenersInterpreterListenerTemplateUseCommand,
)
from consortium.client.models.context_models import UseListenerTemplateContext
from consortium.client.models.template_models import TemplateInUse


class ListenerTemplateUseCommand(
    ListenersInterpreterListenerTemplateUseCommand[UseListenerTemplateContext]
):
    def _get_current_template(
        self,
        context: UseListenerTemplateContext,
    ) -> TemplateInUse:
        return context.listener_template
