from math import floor

from rich.table import Table
from rich.text import Text

from consortium.api.models.agent_generator_models import AgentGeneratorModel
from consortium.client.utils.formatter_utils import (
    format_agent_generator_state_string_with_color,
)
from consortium.client.utils.printer_utils import console
from consortium.client.utils.ui_utils import add_table_row
from consortium.terminal.support import supports_unicode


def display_all_agent_generators(
    all_agent_generators: list[AgentGeneratorModel],
) -> None:
    table = Table(title="Agent Generators", highlight=True)
    table.add_column("Agent Generator ID")
    table.add_column("Agent Type")
    table.add_column("Name")
    table.add_column("Build Progress")
    table.add_column("Status")

    progress_bar_length = 10
    empty_chr, full_chr = ("░", "█") if supports_unicode() else (".", "#")

    for agent_generator in all_agent_generators:
        total_build_steps = len(agent_generator.agent_generator_build_steps)

        # Handle agent generator having an empty list of build steps edge case
        if total_build_steps == 0:
            add_table_row(
                table,
                agent_generator.agent_generator_id,
                agent_generator.agent_type,
                agent_generator.name,
                f"[{progress_bar_length * empty_chr}] 0/0: N/A (N/A)",
                Text.from_markup(
                    format_agent_generator_state_string_with_color(
                        agent_generator.status.state
                    ),
                    emoji=False,
                ),
            )
            continue

        completed_build_steps = 0
        current_build_step = agent_generator.agent_generator_build_steps[0]
        for build_step in agent_generator.agent_generator_build_steps:
            current_build_step = build_step
            if build_step.status.state == "COMPLETED":
                completed_build_steps += 1
            else:
                break  # Stop counting at the first non-completed step
        filled = floor(completed_build_steps / total_build_steps * progress_bar_length)
        progress_bar_str = (
            "[" + (full_chr * filled + empty_chr * (progress_bar_length - filled)) + "]"
        )
        # Cap at total so the last completed step shows N/N, not (N+1)/N
        current_step_display = min(completed_build_steps + 1, total_build_steps)
        build_progress_text = Text(
            f"{progress_bar_str} "
            f"{current_step_display}/{total_build_steps}: "
            f"{current_build_step.name} ("
        )
        build_progress_text.append_text(
            Text.from_markup(
                format_agent_generator_state_string_with_color(
                    current_build_step.status.state
                ),
                emoji=False,
            )
        )
        build_progress_text.append(")")
        add_table_row(
            table,
            agent_generator.agent_generator_id,
            agent_generator.agent_type,
            agent_generator.name,
            build_progress_text,
            Text.from_markup(
                format_agent_generator_state_string_with_color(
                    agent_generator.status.state,
                ),
                emoji=False,
            ),
        )
    console.print(table, "")
