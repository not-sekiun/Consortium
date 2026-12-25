from rich.table import Table

from consortium.api.models.agent_template_models import AgentTemplateModel
from consortium.client.utils.formatter_utils import (
    format_list_as_multi_line_bulleted_string,
)
from consortium.client.utils.printer_utils import console
from consortium.client.utils.ui_utils import (
    add_id_column,
    add_table_row,
    create_id_cell,
)


def display_all_agent_templates(
    all_agent_templates: list[AgentTemplateModel],
    full_id: bool,
) -> None:
    table = Table(title="Agent Templates", highlight=True)
    add_id_column(table=table, name="Agent Template ID")
    table.add_column("Name")
    table.add_column("Agent Type")
    for agent_template in all_agent_templates:
        add_table_row(
            table,
            create_id_cell(
                resource_id=agent_template.agent_template_id, full_id=full_id
            ),
            agent_template.name,
            agent_template.agent_type,
        )
    console.print(table, "")


def display_agent_template_info(agent_template: AgentTemplateModel) -> None:
    table = Table(title="Agent Template Information", highlight=True)
    table.add_column("Information")
    table.add_column("Data")
    add_table_row(
        table,
        "Agent Template ID",
        agent_template.agent_template_id,
    )
    add_table_row(
        table,
        "Label",
        agent_template.label,
    )
    add_table_row(table, "Name", agent_template.name)
    add_table_row(table, "Description", agent_template.description)
    add_table_row(table, "Version", agent_template.version)
    add_table_row(
        table,
        "Compatible Framework Version",
        agent_template.compatible_framework_version,
    )
    add_table_row(
        table,
        "Authors",
        format_list_as_multi_line_bulleted_string(input_list=agent_template.authors),
    )
    add_table_row(
        table,
        "Agent Type",
        agent_template.agent_type,
    )
    add_table_row(
        table,
        "Compatible Listener Types",
        format_list_as_multi_line_bulleted_string(
            input_list=agent_template.compatible_listener_types,
        ),
    )
    console.print(table, "")
