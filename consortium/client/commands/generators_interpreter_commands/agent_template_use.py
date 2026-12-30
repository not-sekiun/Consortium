from __future__ import annotations

from typing import TYPE_CHECKING

from consortium.api.models.agent_template_models import AgentTemplateModel
from consortium.client.commands.base_commands import BaseTemplateUseCommand
from consortium.client.models.context_models import ConnectedContext
from consortium.client.models.interpreter_signal_models import (
    InterpreterSignal,
    SwitchUseAgentTemplateInterpreterSignal,
)
from consortium.client.repl_interface.autocompletes import Autocomplete

if TYPE_CHECKING:
    from consortium.api.rest import RestAPI


class AgentTemplateUseCommand[TContext: ConnectedContext = ConnectedContext](
    BaseTemplateUseCommand[TContext]
):
    description = (
        "Use an agent template to create a new agent generator by switching to its "
        "context"
    )
    group = "Agent Template Management Commands"
    autocompletes = Autocomplete.AGENT_TEMPLATE_ID
    template_kind = "agent template"
    template_id_arg = "agent_template_id"

    def _get_list_method(self, rest_api: RestAPI):
        return rest_api.get_all_agent_templates

    async def _get_template_by_id(
        self,
        rest_api: RestAPI,
        template_id: str,
    ) -> AgentTemplateModel:
        return await rest_api.get_agent_template(
            agent_template_id=template_id,
        )

    def _build_switch_signal(self, template: AgentTemplateModel) -> InterpreterSignal:
        return SwitchUseAgentTemplateInterpreterSignal(agent_template=template)
