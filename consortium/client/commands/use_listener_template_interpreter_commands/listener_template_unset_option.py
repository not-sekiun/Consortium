from consortium.client.commands.base_commands import BaseTemplateUnsetOptionCommand
from consortium.client.models.context_models import UseListenerTemplateContext
from consortium.client.models.template_models import TemplateInUse


class ListenerTemplateUnsetOptionCommand(
    BaseTemplateUnsetOptionCommand[UseListenerTemplateContext]
):
    description = "Unset the current listener template's option to an empty value"
    group = "Listener Template Management Commands"
    template_kind = "listener template"

    def _get_template(self, context: UseListenerTemplateContext) -> TemplateInUse:
        return context.listener_template
