from rich.table import Table
from rich.text import Text

from consortium.api.models.listener_models import ListenerModel
from consortium.client.utils.formatter_utils import (
    format_listener_state_string_with_color,
)
from consortium.client.utils.printer_utils import console
from consortium.client.utils.ui_utils import add_table_row


def display_all_listeners(all_listeners: list[ListenerModel]) -> None:
    table = Table(title="Listeners", highlight=True)
    table.add_column("Listener ID")
    table.add_column("Listener Type")
    table.add_column("Name")
    table.add_column("Endpoint")
    table.add_column("Status")
    for listener in all_listeners:
        add_table_row(
            table,
            listener.listener_id,
            listener.listener_type.name,
            listener.name,
            listener.endpoint,
            Text.from_markup(
                format_listener_state_string_with_color(
                    listener.status.state,
                ),
                emoji=False,
            ),
        )
    console.print(table, "")
