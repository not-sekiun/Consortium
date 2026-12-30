from __future__ import annotations

from typing import TYPE_CHECKING

from consortium.api.models.listener_template_models import ListenerTemplateModel
from consortium.client.commands.base_commands import BaseTemplateUseCommand
from consortium.client.models.context_models import ConnectedContext
from consortium.client.models.interpreter_signal_models import (
    InterpreterSignal,
    SwitchUseListenerTemplateInterpreterSignal,
)
from consortium.client.repl_interface.autocompletes import Autocomplete

if TYPE_CHECKING:
    from consortium.api.rest import RestAPI


class ListenerTemplateUseCommand[TContext: ConnectedContext = ConnectedContext](
    BaseTemplateUseCommand[TContext]
):
    description = (
        "Use a listener template to create a new listener by switching to its context"
    )
    group = "Listener Template Management Commands"
    autocompletes = Autocomplete.LISTENER_TEMPLATE_ID
    template_kind = "listener template"
    template_id_arg = "listener_template_id"

    def _get_list_method(self, rest_api: RestAPI):
        return rest_api.get_all_listener_templates

    async def _get_template_by_id(
        self,
        rest_api: RestAPI,
        template_id: str,
    ) -> ListenerTemplateModel:
        return await rest_api.get_listener_template(
            listener_template_id=template_id,
        )

    def _build_switch_signal(
        self, template: ListenerTemplateModel
    ) -> InterpreterSignal:
        return SwitchUseListenerTemplateInterpreterSignal(listener_template=template)
