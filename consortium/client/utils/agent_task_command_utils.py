from rich.table import Table
from rich.text import Text

from consortium.api.models.event_log_models import EventLogModel
from consortium.client.utils.event_log_command_utils import create_event_log_table
from consortium.client.utils.formatter_utils import (
    format_agent_task_status_string_with_color,
    format_datetime_as_human_readable_str,
    format_dict_as_multi_line_key_value_string,
)
from consortium.client.utils.ui_utils import add_table_row


def create_task_info_and_task_events_tables(task: dict) -> tuple[Table, Table]:
    task_info_table = Table(title="Task Information", highlight=True)
    task_info_table.add_column("Information")
    task_info_table.add_column("Data")
    add_table_row(task_info_table, "Task ID", task["task_id"])
    add_table_row(task_info_table, "Command", task["command"])
    add_table_row(
        task_info_table,
        "Arguments",
        format_dict_as_multi_line_key_value_string(input_dict=task["arguments"]),
    )
    status_text = Text.from_markup(
        format_agent_task_status_string_with_color(task["status"]["state"]),
        emoji=False,
    )
    if task["status"]["error"]:
        status_text.append(f" ({task['status']['error']['message']})")
    add_table_row(task_info_table, "Status", status_text)
    add_table_row(
        task_info_table,
        "Current Progress",
        f"{task['event_log']['current_progress']['message']} "
        f"({task['event_log']['current_progress']['percent_complete']}% complete)"
        if task["event_log"]["current_progress"]
        else "N/A",
    )
    add_table_row(
        task_info_table,
        "Datetime Created",
        format_datetime_as_human_readable_str(
            datetime_str=task["datetime_created"], include_elapsed_time=True
        ),
    )
    add_table_row(
        task_info_table,
        "Datetime Started",
        format_datetime_as_human_readable_str(
            datetime_str=task["datetime_started"], include_elapsed_time=True
        )
        if task["datetime_started"] is not None
        else "N/A",
    )
    add_table_row(
        task_info_table,
        "Datetime Completed",
        format_datetime_as_human_readable_str(
            datetime_str=task["datetime_completed"], include_elapsed_time=True
        )
        if task["datetime_completed"] is not None
        else "N/A",
    )

    task_events_table = create_event_log_table(
        # Tasks are still JSON here until the task commands move to the models.
        event_log=EventLogModel.model_validate(task["event_log"]),
        title="Task Events Information",
    )

    return task_info_table, task_events_table
