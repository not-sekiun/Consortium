from rich.table import Table
from rich.text import Text

from consortium.api.models.agent_generator_models import AgentGeneratorModel
from consortium.client.utils.formatter_utils import (
    format_agent_generator_state_string_with_color,
)
from consortium.client.utils.printer_utils import console
from consortium.client.utils.ui_utils import add_table_row
from consortium.terminal.support import supports_unicode

_PROGRESS_BAR_LENGTH = 10


# A line, heavy as far as the build got, then the step that it is at. `info` has the
# state of each step.
def _create_build_progress(agent_generator: AgentGeneratorModel) -> Text:
    build_steps = agent_generator.agent_generator_build_steps
    total = len(build_steps)
    completed = 0
    for build_step in build_steps:
        if build_step.status.state != "COMPLETED":
            break
        completed += 1

    match agent_generator.status.state:
        case "COMPLETED":
            color = "green"
        case "ERRORED" | "FATAL":
            color = "red"
        case _:
            color = "yellow"
    done_chr, rest_chr = ("━", "─") if supports_unicode() else ("=", "-")
    filled = _PROGRESS_BAR_LENGTH * completed // total if total else 0
    progress = Text.assemble(
        (done_chr * filled, f"bold {color}"),
        (rest_chr * (_PROGRESS_BAR_LENGTH - filled), "dim"),
    )
    if not build_steps:
        return progress.append(" 0/0")
    # The last step stays the current one once it completes.
    current = min(completed, total - 1)
    return progress.append(f" {current + 1}/{total} {build_steps[current].name}")


def display_all_agent_generators(
    all_agent_generators: list[AgentGeneratorModel],
) -> None:
    table = Table(title="Agent Generators", highlight=True)
    table.add_column("Agent Generator ID")
    table.add_column("Name")
    table.add_column("Agent Type")
    table.add_column("Build Progress")
    table.add_column("Status")

    for agent_generator in all_agent_generators:
        add_table_row(
            table,
            agent_generator.agent_generator_id,
            agent_generator.name,
            agent_generator.agent_type,
            _create_build_progress(agent_generator=agent_generator),
            Text.from_markup(
                format_agent_generator_state_string_with_color(
                    agent_generator.status.state,
                ),
                emoji=False,
            ),
        )
    console.print(table, "")
