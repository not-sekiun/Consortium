from rich.table import Table

from consortium.api.models.listener_template_models import ListenerTemplateModel
from consortium.api.rest import RestAPI
from consortium.client.utils.formatter_utils import (
    format_list_as_multi_line_bulleted_string,
)
from consortium.client.utils.printer_utils import console
from consortium.client.utils.ui_utils import (
    add_id_column,
    add_table_row,
    create_id_cell,
)


def display_all_listener_templates(
    all_listener_templates: list[ListenerTemplateModel],
    full_id: bool,
) -> None:
    table = Table(title="Listener Templates", highlight=True)
    add_id_column(table=table, name="Listener Template ID")
    table.add_column("Name")
    table.add_column("Listener Type")
    for listener_template in all_listener_templates:
        add_table_row(
            table,
            create_id_cell(
                resource_id=listener_template.listener_template_id, full_id=full_id
            ),
            listener_template.name,
            listener_template.listener_type,
        )
    console.print(table, "")


async def display_listener_template_info(
    rest_api: RestAPI,
    listener_template_id: str,
) -> None:
    listener_template = await rest_api.get_listener_template_by_listener_template_id(
        listener_template_id=listener_template_id,
    )
    table = Table(title="Listener Template Information", highlight=True)
    table.add_column("Information")
    table.add_column("Data")
    add_table_row(
        table,
        "Listener Template ID",
        listener_template.listener_template_id,
    )
    add_table_row(
        table,
        "Label",
        listener_template.label,
    )
    add_table_row(table, "Name", listener_template.name)
    add_table_row(table, "Description", listener_template.description)
    add_table_row(table, "Version", listener_template.version)
    add_table_row(
        table,
        "Compatible Framework Version",
        listener_template.compatible_framework_version,
    )
    add_table_row(
        table,
        "Authors",
        format_list_as_multi_line_bulleted_string(input_list=listener_template.authors),
    )
    add_table_row(
        table,
        "Listener Type",
        listener_template.listener_type,
    )
    add_table_row(
        table,
        "Compatible Agent Templates",
        format_list_as_multi_line_bulleted_string(
            input_list=[
                agent_template.name
                for agent_template in listener_template.compatible_agent_templates
            ]
        ),
    )
    console.print(table, "")
