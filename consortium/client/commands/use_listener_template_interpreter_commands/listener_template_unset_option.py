from typing import Any

from consortium.client.commands.base_commands import BaseTemplateUnsetOptionCommand
from consortium.client.models.context_models import UseListenerTemplateContext


class ListenerTemplateUnsetOptionCommand(
    BaseTemplateUnsetOptionCommand[UseListenerTemplateContext]
):
    description = "Unset the current listener template's option to an empty value"
    group = "Listener Template Management Commands"
    template_kind = "listener template"

    def _get_template(self, context: UseListenerTemplateContext) -> dict[str, Any]:
        return context.listener_template
