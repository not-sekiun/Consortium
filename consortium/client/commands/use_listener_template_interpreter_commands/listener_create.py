from __future__ import annotations

from typing import TYPE_CHECKING, Any

from consortium.client.commands.base_commands import BaseTemplateCreateCommand
from consortium.client.models.context_models import UseListenerTemplateContext
from consortium.client.models.template_models import TemplateInUse
from consortium.client.utils.formatter_utils import format_argparse_epilog

if TYPE_CHECKING:
    from consortium.api.models.listener_models import ListenerModel
    from consortium.api.rest import RestAPI


class ListenerCreateCommand(BaseTemplateCreateCommand[UseListenerTemplateContext]):
    description = (
        "Create a listener from the current listener template and start it "
        "(use --no-start to skip starting)"
    )
    epilog = format_argparse_epilog(
        """
        Examples:
          create
          create --no-start
          create -n "My listener"
          create -n "My listener" -d "Catches the long haul implants"
        """,
    )
    group = "Listener Management Commands"
    template_id_key = "listener_template_id"
    resource_kind = "listener"
    resource_id_key = "listener_id"

    def _get_template(self, context: UseListenerTemplateContext) -> TemplateInUse:
        return context.listener_template

    async def _create_resource(
        self,
        rest_api: RestAPI,
        template_id: str,
        option_values: dict[str, Any],
        name: str | None,
        description: str,
    ) -> ListenerModel:
        return await rest_api.create_listener_through_listener_template_by_listener_template_id(
            listener_template_id=template_id,
            listener_template_option_values=option_values,
            name=name,
            description=description,
        )

    async def _start_resource(
        self,
        rest_api: RestAPI,
        resource_id: str,
    ) -> None:
        await rest_api.start_listener_by_listener_id(
            listener_id=resource_id,
        )
