from __future__ import annotations

from argparse import Namespace
from typing import TYPE_CHECKING

from pydantic import JsonValue
from rich.table import Table

from consortium.api.models.repository_models import ArtifactModel
from consortium.client.commands.base_commands import BaseRepositoryResourceCommand
from consortium.client.repl_interface.autocompletes import Autocomplete
from consortium.client.utils.agent_command_utils import display_agent_info
from consortium.client.utils.formatter_utils import format_argparse_epilog
from consortium.client.utils.printer_utils import print_warning
from consortium.client.utils.ui_utils import add_table_row

if TYPE_CHECKING:
    from consortium.api.rest import RestAPI


class ArtifactCommand(BaseRepositoryResourceCommand[ArtifactModel]):
    name = "artifact"
    description = "Manage artifacts through its sub-commands"
    epilog = format_argparse_epilog(
        """
        Examples:
          artifact list
          artifact info 123e4567-e89b-12d3-a456-426614174000
          artifact download 123e4567-e89b-12d3-a456-426614174000
          artifact rename 123e4567-e89b-12d3-a456-426614174000 "New name"
          artifact describe 123e4567-e89b-12d3-a456-426614174000 "New description"
          artifact remove 123e4567-e89b-12d3-a456-426614174000

        Notes:
          Every sub-command carries its own help, for example:
            artifact download --help
        """,
    )
    resource_plural = "artifacts"
    resource_article = "an"
    resource_id_column = "Artifact ID"
    resource_list_extra_column = "Produced By"
    info_verbose_help = (
        "Display verbose information about the agent that uploaded the artifact."
    )
    info_verbose_epilog_line = "Display agent information"
    autocompletes = {
        "list": None,
        "info": Autocomplete.ARTIFACT_ID,
        "download": Autocomplete.ARTIFACT_ID,
        "rename": Autocomplete.ARTIFACT_ID,
        "describe": Autocomplete.ARTIFACT_ID,
        "remove": Autocomplete.ARTIFACT_ID,
    }

    async def _get_all_resources(self, rest_api: RestAPI) -> list[ArtifactModel]:
        return await rest_api.get_all_artifacts()

    async def _get_resource_by_id(
        self, rest_api: RestAPI, resource_id: str
    ) -> ArtifactModel:
        return await rest_api.get_artifact_by_resource_id(resource_id=resource_id)

    async def _update_resource_by_id(
        self, rest_api: RestAPI, resource_id: str, attributes: dict[str, JsonValue]
    ) -> ArtifactModel:
        return await rest_api.update_artifact_by_resource_id(
            resource_id=resource_id, new_artifact_attributes=attributes
        )

    async def _delete_resource_by_id(self, rest_api: RestAPI, resource_id: str) -> None:
        await rest_api.delete_artifact_by_resource_id(resource_id=resource_id)

    def _download_resource_by_id(self, rest_api: RestAPI, resource_id: str):
        return rest_api.download_artifact_by_resource_id(resource_id=resource_id)

    def _format_list_extra_column(self, resource: ArtifactModel) -> str:
        agent = resource.data.agent
        return agent.name if agent is not None else "N/A"

    def _add_extra_info_rows(self, table: Table, resource: ArtifactModel) -> None:
        agent = resource.data.agent
        add_table_row(
            table,
            "Produced By Agent",
            f"{agent.name} ({agent.agent_id}) of type '{agent.agent_type}'"
            if agent is not None
            else "N/A",
        )

    def _render_extra_info_tables(
        self, resource: ArtifactModel, parsed_args: Namespace
    ) -> None:
        if parsed_args.verbose:
            resolved_agent = resource.data.resolved_agent
            if resolved_agent is not None:
                # The agent display still takes the agent's JSON until the agent
                # commands move to the typed models.
                display_agent_info(
                    agent=resolved_agent.model_dump(mode="json"), verbose=False
                )
            else:
                print_warning(
                    "The agent that produced this artifact no longer exists; "
                    "its detailed information cannot be displayed."
                )
