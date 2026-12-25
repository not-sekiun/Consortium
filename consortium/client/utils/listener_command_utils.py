from rich.table import Table
from rich.text import Text

from consortium.api.models.listener_models import ListenerModel
from consortium.client.utils.formatter_utils import (
    format_listener_state_string_with_color,
)
from consortium.client.utils.printer_utils import console
from consortium.client.utils.ui_utils import (
    add_id_column,
    add_table_row,
    create_id_cell,
)


def display_all_listeners(all_listeners: list[ListenerModel], full_id: bool) -> None:
    table = Table(title="Listeners", highlight=True)
    add_id_column(table=table, name="Listener ID")
    table.add_column("Name")
    table.add_column("Listener Type")
    table.add_column("Endpoint")
    table.add_column("Status")
    for listener in all_listeners:
        add_table_row(
            table,
            create_id_cell(resource_id=listener.listener_id, full_id=full_id),
            listener.name,
            listener.listener_type,
            listener.endpoint,
            Text.from_markup(
                format_listener_state_string_with_color(
                    listener.status.state,
                ),
                emoji=False,
            ),
        )
    console.print(table, "")
