from rich.table import Table
from rich.text import Text

from consortium.api.models.agent_generator_models import AgentGeneratorModel
from consortium.client.utils.formatter_utils import (
    format_agent_generator_state_string_with_color,
)
from consortium.client.utils.printer_utils import console
from consortium.client.utils.ui_utils import (
    add_id_column,
    add_table_row,
    create_id_cell,
)
from consortium.terminal.support import supports_unicode

_PROGRESS_BAR_LENGTH = 10


# A line, heavy as far as the build got, and the number of completed steps.
def _create_build_progress(state: str, completed: int, total: int) -> Text:
    match state:
        case "COMPLETED":
            color = "green"
        case "ERRORED" | "FATAL":
            color = "red"
        case _:
            color = "yellow"
    done_chr, rest_chr = ("━", "─") if supports_unicode() else ("=", "-")
    filled = _PROGRESS_BAR_LENGTH * completed // total if total else 0
    return Text.assemble(
        (done_chr * filled, f"bold {color}"),
        (rest_chr * (_PROGRESS_BAR_LENGTH - filled), "dim"),
        f" {completed}/{total}",
    )


def display_all_agent_generators(
    all_agent_generators: list[AgentGeneratorModel],
    full_id: bool,
) -> None:
    table = Table(title="Agent Generators", highlight=True)
    add_id_column(table=table, name="Agent Generator ID")
    table.add_column("Name")
    table.add_column("Agent Type")
    table.add_column("Build Progress")
    table.add_column("Current Step")
    table.add_column("Status")

    for agent_generator in all_agent_generators:
        build_steps = agent_generator.agent_generator_build_steps
        completed = 0
        for build_step in build_steps:
            if build_step.status.state != "COMPLETED":
                break
            completed += 1
        add_table_row(
            table,
            create_id_cell(
                resource_id=agent_generator.agent_generator_id, full_id=full_id
            ),
            agent_generator.name,
            agent_generator.agent_type,
            _create_build_progress(
                state=agent_generator.status.state,
                completed=completed,
                total=len(build_steps),
            ),
            build_steps[completed].name if completed < len(build_steps) else "",
            Text.from_markup(
                format_agent_generator_state_string_with_color(
                    agent_generator.status.state,
                ),
                emoji=False,
            ),
        )
    console.print(table, "")
