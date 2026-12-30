from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

from rich.table import Table
from rich.text import Text

import consortium.client.client_singletons as client_singletons
from consortium.api.exceptions import (
    ConsortiumAPIError,
    RestAPIError,
    RestAPIOperationError,
)
from consortium.client.exceptions.client_session_exceptions import (
    BaseClientSessionError,
)
from consortium.client.exceptions.client_sessions_service_exceptions import (
    ClientSessionNotFoundError,
)
from consortium.client.ui.banner import unless_forbidden
from consortium.client.ui.console import console
from consortium.client.ui.formatters import (
    format_datetime_as_human_readable_str,
    format_role_str_with_color,
)
from consortium.client.ui.messages import print_error, print_error_detail, print_success
from consortium.client.ui.tables import add_id_column, add_table_row, create_id_cell
from consortium.client.utils.commands.resource_ids import resolve_id

if TYPE_CHECKING:
    from consortium.client.client_session import ClientSession

client_sessions_service = client_singletons.client_sessions_service


# The client holds its sessions itself, so their IDs are looked up here, by the same rules
# as those of the server.
async def resolve_client_session_id(typed_id: str) -> str | None:
    async def list_client_sessions(id_prefix: str, limit: int) -> list[ClientSession]:
        prefix = id_prefix.replace("-", "").lower()
        return [
            client_session
            for client_session in client_sessions_service.get_all()
            if str(client_session.client_session_id).replace("-", "").startswith(prefix)
        ][:limit]

    return await resolve_id(
        typed_id=typed_id,
        list_method=list_client_sessions,
        id_field="client_session_id",
        kind="client session",
    )


async def disconnect_client_session(client_session_id: str | uuid.UUID) -> None:
    try:
        client_session = client_sessions_service.get(
            client_session_id=client_session_id,
        )
        await client_sessions_service.delete(
            client_session_id=client_session_id,
        )
        print_success(
            f"Disconnected {client_session} from server "
            f"{client_session.remote_host}:{client_session.remote_port}"
        )
    except ClientSessionNotFoundError as exc:
        print_error(str(exc))
    except (BaseClientSessionError, ConsortiumAPIError, OSError) as exc:
        print_error(
            f"Removed local client session '{client_session_id}', but disconnect failed.",
            exc=exc,
        )


def describe_client_session(
    client_session_id: str | uuid.UUID,
    description: str,
) -> None:
    try:
        client_session = client_sessions_service.get(
            client_session_id=client_session_id,
        )
    except ClientSessionNotFoundError as exc:
        print_error(str(exc))
        return

    client_session.description = description
    print_success(
        f"Updated {client_session} description to '{client_session.description}'"
    )


# Client sessions are held client side by the client sessions service rather than
# fetched from a server, so they are sourced here rather than passed in, matching every
# other client session util.
def display_all_client_sessions(full_id: bool) -> None:
    table = Table(title="Client Sessions", highlight=True)
    add_id_column(table=table)
    table.add_column("Name")
    table.add_column("Username")
    table.add_column("Remote Host")
    table.add_column("Remote Port")
    for client_session in client_sessions_service.get_all():
        add_table_row(
            table,
            create_id_cell(
                resource_id=client_session.client_session_id, full_id=full_id
            ),
            str(client_session.name),
            str(client_session.username),
            str(client_session.remote_host),
            str(client_session.remote_port),
        )
    console.print(table, "")


def display_all_servers() -> None:
    table = Table(title="Servers", highlight=True)
    table.add_column("Name")
    table.add_column("Username")
    table.add_column("Remote Host")
    table.add_column("Remote Port")
    table.add_column("TLS")
    for name, server in client_sessions_service.servers.items():
        add_table_row(
            table,
            name,
            server.username,
            server.remote_host,
            str(server.remote_port),
            str(server.use_tls),
        )
    console.print(table, "")


async def display_client_session_info(
    client_session_id: str | uuid.UUID,
    show_password: bool,
    is_current_session: bool,
) -> None:
    try:
        client_session = client_sessions_service.get(
            client_session_id=client_session_id,
        )
    except ClientSessionNotFoundError as exc:
        print_error(str(exc))
        return

    try:
        own_user_info = await unless_forbidden(client_session.rest_api.get_own_user())
        server_release = await unless_forbidden(
            client_session.rest_api.get_server_release()
        )
    except RestAPIError as exc:
        # The interpreter reports it, and removes the session if it has ended. It would
        # remove the current session for the error of another one.
        if is_current_session:
            raise
        print_error(
            f"Failed to retrieve information for client session '{client_session_id}'.",
            exc=exc,
        )
        if isinstance(exc, RestAPIOperationError) and exc.detail:
            print_error_detail(exc.detail)
        return
    if server_release is None:
        release_description = "N/A"
    else:
        release_description = f"v{server_release.version} ({server_release.codename})"
        if server_release.datetime_released is None:
            release_description += " (release date unknown)"
        else:
            release_description += (
                " released "
                f"{format_datetime_as_human_readable_str(datetime_str=server_release.datetime_released)}"
            )

    table = Table(title="Client Session Information", highlight=True)
    table.add_column("Information")
    table.add_column("Data")
    add_table_row(
        table,
        "Client Session ID",
        str(client_session.client_session_id),
    )
    add_table_row(table, "Name", client_session.name)
    add_table_row(table, "Description", client_session.description)
    add_table_row(table, "Username", client_session.username)
    add_table_row(
        table,
        "Password",
        Text(client_session.password.get_secret_value())
        if show_password
        else "********",
    )
    add_table_row(table, "Remote Host", client_session.remote_host)
    add_table_row(table, "Remote Port", str(client_session.remote_port))
    add_table_row(table, "TLS", str(client_session.use_tls))
    add_table_row(
        table,
        "Role",
        "N/A"
        if own_user_info is None
        else Text.from_markup(
            format_role_str_with_color(role=own_user_info.role.name),
            emoji=False,
        ),
    )
    add_table_row(table, "Connected", str(client_session.connected))
    add_table_row(
        table,
        "Datetime Connected",
        format_datetime_as_human_readable_str(
            datetime_str=client_session.datetime_connected,
            include_elapsed_time=True,
        )
        if client_session.datetime_connected is not None
        else "N/A",  # The else block should technically never fire
    )
    add_table_row(table, "Server Release", release_description)
    console.print(table, "")


def rename_client_session(client_session_id: str | uuid.UUID, name: str) -> None:
    try:
        client_session = client_sessions_service.get(
            client_session_id=client_session_id,
        )
    except ClientSessionNotFoundError as exc:
        print_error(str(exc))
        return

    # Store the previous client session string for the success
    # message to demonstrate the change in name.
    previous_client_session_str = str(client_session)
    client_session.name = name
    print_success(
        f"Renamed client session {previous_client_session_str} to '{client_session.name}'"
    )
