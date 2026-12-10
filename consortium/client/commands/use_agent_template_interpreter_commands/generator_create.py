from __future__ import annotations

from typing import TYPE_CHECKING, Any

from consortium.client.commands.base_commands import BaseTemplateCreateCommand
from consortium.client.models.context_models import UseAgentTemplateContext
from consortium.client.models.template_models import TemplateInUse
from consortium.client.utils.formatter_utils import format_argparse_epilog

if TYPE_CHECKING:
    from consortium.api.models.agent_generator_models import AgentGeneratorModel
    from consortium.api.rest import RestAPI


class GeneratorCreateCommand(BaseTemplateCreateCommand[UseAgentTemplateContext]):
    description = (
        "Create an agent generator from the current agent template and start it "
        "(use --no-start to skip starting)"
    )
    epilog = format_argparse_epilog(
        """
        Examples:
          create
          create --no-start
          create -n "My agent generator"
          create -n "My agent generator" -d "Generates the long haul implants"
        """,
    )
    group = "Agent Generator Management Commands"
    template_id_key = "agent_template_id"
    resource_kind = "agent generator"
    resource_id_key = "agent_generator_id"

    def _get_template(self, context: UseAgentTemplateContext) -> TemplateInUse:
        return context.agent_template

    async def _create_resource(
        self,
        rest_api: RestAPI,
        template_id: str,
        option_values: dict[str, Any],
        name: str | None,
        description: str,
    ) -> AgentGeneratorModel:
        return await rest_api.create_agent_generator_through_agent_template_by_agent_template_id(
            agent_template_id=template_id,
            agent_template_option_values=option_values,
            name=name,
            description=description,
        )

    async def _start_resource(
        self,
        rest_api: RestAPI,
        resource_id: str,
    ) -> None:
        await rest_api.start_agent_generator_by_agent_generator_id(
            agent_generator_id=resource_id,
        )
