from __future__ import annotations

from typing import TYPE_CHECKING, Any

from consortium.client.commands.base_commands import BaseParameterUpdateCommand
from consortium.client.repl_interface.autocompletes import Autocomplete
from consortium.client.utils.commands.resource_ids import resolve_agent_generator_id

if TYPE_CHECKING:
    from consortium.api.models.option_models import OptionModel
    from consortium.api.rest import RestAPI


class GeneratorUpdateCommand(BaseParameterUpdateCommand):
    description = (
        "Update the configuration parameters of an existing non-running agent generator"
    )
    group = "Agent Generator Management Commands"
    autocompletes = Autocomplete.AGENT_GENERATOR_ID_WITH_PARAMETERS
    resource_kind = "agent generator"
    resource_article = "an"
    resource_id_arg = "agent_generator_id"

    async def _resolve_resource_id(
        self,
        rest_api: RestAPI,
        typed_id: str,
    ) -> str | None:
        return await resolve_agent_generator_id(rest_api=rest_api, typed_id=typed_id)

    async def _get_template_options(
        self,
        rest_api: RestAPI,
        resource_id: str,
    ) -> dict[str, OptionModel]:
        agent_generator = await rest_api.get_agent_generator(
            agent_generator_id=resource_id,
        )
        agent_template = await rest_api.get_agent_template(
            agent_template_id=str(
                agent_generator.creating_agent_template.agent_template_id
            ),
        )
        return agent_template.options

    async def _update_resource_parameter(
        self,
        rest_api: RestAPI,
        resource_id: str,
        parameter_name: str,
        parameter_value: Any,
    ) -> None:
        await rest_api.update_agent_generator(
            agent_generator_id=resource_id,
            parameters={parameter_name: parameter_value},
        )
