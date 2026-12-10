from consortium.client.commands.base_commands import BaseTemplateResetOptionCommand
from consortium.client.models.context_models import UseListenerTemplateContext
from consortium.client.models.template_models import TemplateInUse


class ListenerTemplateResetOptionCommand(
    BaseTemplateResetOptionCommand[UseListenerTemplateContext]
):
    description = "Reset the current listener template's option to its default value"
    group = "Listener Template Management Commands"
    template_kind = "listener template"

    def _get_template(self, context: UseListenerTemplateContext) -> TemplateInUse:
        return context.listener_template
