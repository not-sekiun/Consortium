from __future__ import annotations

from typing import TYPE_CHECKING

from consortium.api.models.listener_template_models import (
    ListenerTemplateModel,
    ListenerTemplateSort,
)
from consortium.client.commands.base_commands import BaseTemplateCommand
from consortium.client.models.context_models import ConnectedContext
from consortium.client.repl_interface.autocompletes import Autocomplete
from consortium.client.utils.commands.listener_templates import (
    display_all_listener_templates,
    display_listener_template_info,
)

if TYPE_CHECKING:
    from consortium.api.rest import RestAPI


class ListenerTemplateCommand[TContext: ConnectedContext = ConnectedContext](
    BaseTemplateCommand[TContext]
):
    description = "Manage listener templates through its sub-commands"
    group = "Listener Template Management Commands"
    autocompletes = {
        "list": None,
        "info": Autocomplete.LISTENER_TEMPLATE_ID,
    }
    template_kind = "listener template"
    template_article = "a"
    template_id_arg = "listener_template_id"
    template_sort_type = ListenerTemplateSort

    def _get_list_method(self, rest_api: RestAPI):
        return rest_api.get_all_listener_templates

    def _display_all_templates(
        self, templates: list[ListenerTemplateModel], full_id: bool
    ) -> None:
        display_all_listener_templates(
            all_listener_templates=templates,
            full_id=full_id,
        )

    async def _display_template_info(
        self,
        rest_api: RestAPI,
        template_id: str,
    ) -> None:
        await display_listener_template_info(
            rest_api=rest_api,
            listener_template_id=template_id,
        )
