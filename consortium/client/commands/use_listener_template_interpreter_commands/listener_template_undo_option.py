from consortium.client.commands.base_commands import BaseTemplateUndoOptionCommand
from consortium.client.models.context_models import UseListenerTemplateContext
from consortium.client.models.template_models import TemplateInUse


class ListenerTemplateUndoOptionCommand(
    BaseTemplateUndoOptionCommand[UseListenerTemplateContext]
):
    description = "Undo the last change to the current listener template's options"
    group = "Listener Template Management Commands"

    def _get_template(self, context: UseListenerTemplateContext) -> TemplateInUse:
        return context.listener_template
