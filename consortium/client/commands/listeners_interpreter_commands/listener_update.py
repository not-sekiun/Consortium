from __future__ import annotations

from typing import TYPE_CHECKING, Any

from consortium.client.commands.base_commands import BaseParameterUpdateCommand
from consortium.client.repl_interface.autocompletes import Autocomplete
from consortium.client.utils.commands.resource_ids import resolve_listener_id

if TYPE_CHECKING:
    from consortium.api.models.option_models import OptionModel
    from consortium.api.rest import RestAPI


class ListenerUpdateCommand(BaseParameterUpdateCommand):
    description = (
        "Update the configuration parameters of an existing non-running listener"
    )
    group = "Listener Management Commands"
    autocompletes = Autocomplete.LISTENER_ID_WITH_PARAMETERS
    resource_kind = "listener"
    resource_article = "a"
    resource_id_arg = "listener_id"

    async def _resolve_resource_id(
        self,
        rest_api: RestAPI,
        typed_id: str,
    ) -> str | None:
        return await resolve_listener_id(rest_api=rest_api, typed_id=typed_id)

    async def _get_template_options(
        self,
        rest_api: RestAPI,
        resource_id: str,
    ) -> dict[str, OptionModel]:
        listener = await rest_api.get_listener(
            listener_id=resource_id,
        )
        listener_template = await rest_api.get_listener_template(
            listener_template_id=str(
                listener.creating_listener_template.listener_template_id
            ),
        )
        return listener_template.options

    async def _update_resource_parameter(
        self,
        rest_api: RestAPI,
        resource_id: str,
        parameter_name: str,
        parameter_value: Any,
    ) -> None:
        await rest_api.update_listener(
            listener_id=resource_id,
            parameters={parameter_name: parameter_value},
        )
