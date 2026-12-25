from rich.table import Table
from rich.text import Text

from consortium.api.models.agent_models import AgentModel
from consortium.api.rest import RestAPI
from consortium.client.utils.formatter_utils import (
    format_agent_status_string_with_color,
    format_datetime_as_human_readable_str,
    format_dict_as_multi_line_key_value_string,
    format_list_as_multi_line_bulleted_string,
    format_list_as_single_line_comma_separated_string,
    format_mitre_attack_technique,
    format_opsec_level,
)
from consortium.client.utils.printer_utils import console, print_success
from consortium.client.utils.ui_utils import (
    add_id_column,
    add_table_row,
    create_id_cell,
)


async def describe_agent(
    rest_api: RestAPI,
    agent_id: str,
    description: str,
) -> None:
    agent = await rest_api.get_agent_by_agent_id(
        agent_id=agent_id,
    )
    await rest_api.update_agent_by_agent_id(
        agent_id=agent_id,
        new_agent_attributes={"description": description},
    )
    print_success(
        f"Updated description of agent '{agent.name}' ({agent.agent_id}) "
        f"to '{description}'",
    )


async def rename_agent(
    rest_api: RestAPI,
    agent_id: str,
    name: str,
) -> None:
    agent = await rest_api.get_agent_by_agent_id(
        agent_id=agent_id,
    )
    await rest_api.update_agent_by_agent_id(
        agent_id=agent_id,
        new_agent_attributes={"name": name},
    )
    print_success(f"Renamed agent '{agent.name}' ({agent.agent_id}) to '{name}'")


def display_all_agents(all_agents: list[AgentModel], full_id: bool) -> None:
    table = Table(title="Agents", highlight=True)
    add_id_column(table=table, name="Agent ID")
    table.add_column("Name")
    table.add_column("Agent Type")
    table.add_column("Endpoint")
    table.add_column("Last Checked In")
    table.add_column("Status")
    for agent in all_agents:
        add_table_row(
            table,
            create_id_cell(resource_id=agent.agent_id, full_id=full_id),
            str(agent.name),
            agent.agent_type,
            str(agent.endpoint),
            format_datetime_as_human_readable_str(
                agent.datetime_last_checked_in, include_elapsed_time=True
            ),
            Text.from_markup(
                format_agent_status_string_with_color(
                    status_str=agent.status,
                ),
                emoji=False,
            ),
        )
    console.print(table, "")


def display_agent_info(
    agent: AgentModel,
    verbose: bool,
) -> None:
    # The agent data is passed in already resolved rather than fetched here: callers
    # source it differently (a direct agent lookup for the agent info command, the
    # resolved producing-agent embedded in an artifact for the artifact info command),
    # so this function is purely a renderer over an agent representation.
    agent_info_table = Table(title="Agent Information", highlight=True)
    agent_info_table.add_column("Information")
    agent_info_table.add_column("Data")
    add_table_row(
        agent_info_table,
        "Agent ID",
        agent.agent_id,
    )
    add_table_row(agent_info_table, "Name", str(agent.name))
    add_table_row(agent_info_table, "Description", str(agent.description))
    add_table_row(agent_info_table, "Endpoint", str(agent.endpoint))
    add_table_row(agent_info_table, "Agent Type", agent.agent_type)
    add_table_row(
        agent_info_table,
        "Agent Capabilities",
        format_list_as_single_line_comma_separated_string(
            sorted(agent.capabilities.keys())
        ),
    )
    add_table_row(agent_info_table, "User", str(agent.user))
    add_table_row(agent_info_table, "Running As Admin", str(agent.is_admin))
    add_table_row(agent_info_table, "Operating System", str(agent.os))
    add_table_row(agent_info_table, "System Version", str(agent.version))
    add_table_row(agent_info_table, "System Arch", str(agent.arch))
    add_table_row(agent_info_table, "Process ID", str(agent.pid))
    add_table_row(agent_info_table, "System Locale", str(agent.locale))
    add_table_row(agent_info_table, "Remote IP", str(agent.remote_ip))
    add_table_row(agent_info_table, "Local IP", str(agent.local_ip))
    add_table_row(agent_info_table, "Hostname", str(agent.hostname))
    add_table_row(
        agent_info_table,
        "First Checked In",
        format_datetime_as_human_readable_str(
            datetime_str=agent.datetime_first_checked_in,
            include_elapsed_time=True,
        ),
    )
    add_table_row(
        agent_info_table,
        "Last Checked In",
        format_datetime_as_human_readable_str(
            datetime_str=agent.datetime_last_checked_in,
            include_elapsed_time=True,
        ),
    )
    status_text = Text.from_markup(
        format_agent_status_string_with_color(
            status_str=agent.status,
        ),
        emoji=False,
    )
    if agent.status == "ORPHANED":
        status_text.append(" ")
        status_text.append(
            "(This agent's listener is not currently running. "
            "It may reconnect when the listener becomes available).",
            style="bold magenta",
        )
    elif agent.status == "UNREACHABLE":
        status_text.append(" ")
        status_text.append(
            "(This agent's listener has been deleted. "
            "It will no longer be able to check in).",
            style="bold red",
        )
    add_table_row(agent_info_table, "Status", status_text)
    add_table_row(
        agent_info_table,
        "Connected Listener",
        f"'{agent.connected_listener.name}' ({agent.connected_listener.listener_id})"
        if agent.connected_listener is not None
        else None,
    )
    add_table_row(
        agent_info_table,
        "Agent Data",
        format_dict_as_multi_line_key_value_string(agent.agent_data),
    )
    console.print(agent_info_table, "")

    if verbose:
        # The capability description is deliberately omitted from the information table
        # and rendered in a dedicated "Agent Capabilities Description" table below it to
        # keep the information table compact.
        agent_capabilities_info_table = Table(
            title="Agent Capabilities Information", highlight=True
        )
        agent_capabilities_info_table.add_column("Name")
        agent_capabilities_info_table.add_column("Admin")
        agent_capabilities_info_table.add_column("Supported OSes")
        agent_capabilities_info_table.add_column("OPSEC Level")
        agent_capabilities_info_table.add_column("MITRE ATT&CK Techniques")

        agent_capabilities_description_table = Table(
            title="Agent Capabilities Description", highlight=True
        )
        agent_capabilities_description_table.add_column("Name")
        agent_capabilities_description_table.add_column("Description")

        sorted_agent_capabilities = dict(sorted(agent.capabilities.items()))
        for capability_name, capability in sorted_agent_capabilities.items():
            opsec_level_cell = (
                Text.from_markup(
                    format_opsec_level(opsec_level=capability.opsec_level),
                    emoji=False,
                )
                if capability.opsec_level is not None
                else Text("N/A", style="dim white")
            )
            mitre_techniques_cell = (
                Text.from_markup(
                    format_list_as_multi_line_bulleted_string(
                        list(
                            map(
                                format_mitre_attack_technique,
                                capability.mitre_attack_techniques,
                            )
                        )
                    ),
                    emoji=False,
                )
                if capability.mitre_attack_techniques
                else Text("N/A", style="dim white")
            )
            add_table_row(
                agent_capabilities_info_table,
                capability_name,
                str(capability.requires_admin),
                format_list_as_single_line_comma_separated_string(
                    capability.supported_oses
                ),
                opsec_level_cell,
                mitre_techniques_cell,
            )
            add_table_row(
                agent_capabilities_description_table,
                capability_name,
                capability.description,
            )
        console.print(agent_capabilities_info_table, "")
        console.print(agent_capabilities_description_table, "")
