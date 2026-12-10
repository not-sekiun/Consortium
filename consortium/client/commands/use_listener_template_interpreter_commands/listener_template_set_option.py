from consortium.client.commands.base_commands import BaseTemplateSetOptionCommand
from consortium.client.models.context_models import UseListenerTemplateContext
from consortium.client.models.template_models import TemplateInUse


class ListenerTemplateSetOptionCommand(
    BaseTemplateSetOptionCommand[UseListenerTemplateContext]
):
    description = "Set the current listener template's option to a specific value"
    group = "Listener Template Management Commands"
    template_kind = "listener template"
    template_article = "a"

    def _get_template(self, context: UseListenerTemplateContext) -> TemplateInUse:
        return context.listener_template
