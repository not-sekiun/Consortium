from __future__ import annotations

from argparse import Namespace
from typing import TYPE_CHECKING

from pydantic import JsonValue
from rich.table import Table

from consortium.client.commands.base_commands import BaseRepositoryResourceCommand
from consortium.client.repl_interface.autocompletes import Autocomplete
from consortium.client.utils.agent_template_command_utils import (
    display_agent_template_info,
)
from consortium.client.utils.formatter_utils import (
    format_argparse_epilog,
    format_dict_as_multi_line_bulleted_key_value_string,
)
from consortium.client.utils.printer_utils import console
from consortium.client.utils.ui_utils import add_table_row

if TYPE_CHECKING:
    from consortium.client.client_rest_api import RestAPI


class PayloadCommand(BaseRepositoryResourceCommand):
    name = "payload"
    description = "Manage payloads through its sub-commands"
    epilog = format_argparse_epilog(
        """
        Examples:
          payload list
          payload info 123e4567-e89b-12d3-a456-426614174000
          payload download 123e4567-e89b-12d3-a456-426614174000
          payload rename 123e4567-e89b-12d3-a456-426614174000 "New name"
          payload describe 123e4567-e89b-12d3-a456-426614174000 "New description"
          payload remove 123e4567-e89b-12d3-a456-426614174000

        Notes:
          Every sub-command carries its own help, for example:
            payload download --help
        """,
    )
    resource_plural = "payloads"
    resource_article = "a"
    resource_id_column = "Payload ID"
    resource_list_extra_column = "Agent Type"
    info_verbose_help = "Display full agent template information including all options."
    info_verbose_epilog_line = "Display agent template info"
    autocompletes = {
        "list": None,
        "info": Autocomplete.PAYLOAD_ID,
        "download": Autocomplete.PAYLOAD_ID,
        "rename": Autocomplete.PAYLOAD_ID,
        "describe": Autocomplete.PAYLOAD_ID,
        "remove": Autocomplete.PAYLOAD_ID,
    }

    async def _get_all_resources(self, rest_api: RestAPI) -> list[dict[str, JsonValue]]:
        return await rest_api.get_all_payloads()

    async def _get_resource_by_id(
        self, rest_api: RestAPI, resource_id: str
    ) -> dict[str, JsonValue]:
        return await rest_api.get_payload_by_resource_id(resource_id=resource_id)

    async def _update_resource_by_id(
        self, rest_api: RestAPI, resource_id: str, attributes: dict[str, JsonValue]
    ) -> dict[str, JsonValue]:
        return await rest_api.update_payload_by_resource_id(
            resource_id=resource_id, new_payload_attributes=attributes
        )

    async def _delete_resource_by_id(self, rest_api: RestAPI, resource_id: str) -> None:
        await rest_api.delete_payload_by_resource_id(resource_id=resource_id)

    def _download_resource_by_id(self, rest_api: RestAPI, resource_id: str):
        return rest_api.download_payload_by_resource_id(resource_id=resource_id)

    def _format_list_extra_column(self, resource: dict[str, JsonValue]) -> str:
        resolved_agent_template = (resource["data"] or {}).get(
            "resolved_agent_template"
        )
        if resolved_agent_template is not None:
            return str(resolved_agent_template["agent_type"]["name"])
        return "N/A"

    def _add_extra_info_rows(
        self, table: Table, resource: dict[str, JsonValue]
    ) -> None:
        data = resource["data"]
        add_table_row(
            table,
            "Build Parameters",
            format_dict_as_multi_line_bulleted_key_value_string(
                input_dict=data["build_parameters"]
            ),
        )

    def _render_extra_info_tables(
        self, resource: dict[str, JsonValue], parsed_args: Namespace
    ) -> None:
        data = resource["data"]
        agent_template_reference = data["agent_template"]
        resolved_agent_template = data["resolved_agent_template"]

        if resolved_agent_template is None:
            unresolved_table = Table(title="Agent Template (Summary)", highlight=True)
            unresolved_table.add_column("Information")
            unresolved_table.add_column("Data")
            add_table_row(
                unresolved_table,
                "Template Label",
                str(agent_template_reference["label"]),
            )
            add_table_row(
                unresolved_table,
                "Template Name",
                str(agent_template_reference["name"]),
            )
            add_table_row(unresolved_table, "Status", "Agent template no longer exists")
            console.print(unresolved_table, "")
        elif not parsed_args.verbose:
            summary_table = Table(title="Agent Template (Summary)", highlight=True)
            summary_table.add_column("Information")
            summary_table.add_column("Data")
            add_table_row(
                summary_table,
                "Agent Type",
                str(resolved_agent_template["agent_type"]["name"]),
            )
            add_table_row(
                summary_table,
                "Template ID",
                str(resolved_agent_template["agent_template_id"]),
            )
            add_table_row(
                summary_table,
                "Template Label",
                str(resolved_agent_template["label"]),
            )
            add_table_row(
                summary_table, "Template Name", str(resolved_agent_template["name"])
            )
            console.print(summary_table, "")
        else:
            display_agent_template_info(agent_template=resolved_agent_template)
            options = resolved_agent_template.get("options")
            if options:
                options_table = Table(title="Agent Template Options", highlight=True)
                options_table.add_column("Option")
                options_table.add_column("Option Type")
                options_table.add_column("Description")
                for option_name, option in options.items():
                    add_table_row(
                        options_table,
                        str(option_name),
                        str(option.get("option_type", "")),
                        str(option.get("description", "")),
                    )
                console.print(options_table, "")
