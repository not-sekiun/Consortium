from __future__ import annotations

from typing import TYPE_CHECKING

from consortium.client.commands.base_commands import BaseTemplateCommand
from consortium.client.models.context_models import ConnectedContext
from consortium.client.repl_interface.autocompletes import Autocomplete
from consortium.client.utils.agent_template_command_utils import (
    display_agent_template_info,
    display_all_agent_templates,
)

if TYPE_CHECKING:
    from consortium.api.rest import RestAPI


class AgentTemplateCommand[TContext: ConnectedContext = ConnectedContext](
    BaseTemplateCommand[TContext]
):
    description = "Manage agent templates through its sub-commands"
    group = "Agent Template Management Commands"
    autocompletes = {
        "list": None,
        "info": Autocomplete.AGENT_TEMPLATE_ID,
    }
    template_kind = "agent template"
    template_article = "an"
    template_id_arg = "agent_template_id"

    async def _display_all_templates(self, rest_api: RestAPI, full_id: bool) -> None:
        display_all_agent_templates(
            all_agent_templates=await rest_api.get_all_agent_templates(),
            full_id=full_id,
        )

    async def _display_template_info(
        self,
        rest_api: RestAPI,
        template_id: str,
    ) -> None:
        agent_template = await rest_api.get_agent_template_by_agent_template_id(
            agent_template_id=template_id,
        )
        display_agent_template_info(agent_template=agent_template)
