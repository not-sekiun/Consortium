from typing import Any
from datetime import datetime

from rich.console import Console
from rich.table import Table
from rich import box

from consortium.framework.agents import BaseAgentCapability, Failure, Success
from consortium.framework.options import SingleValueOption


def _human_size(n: int) -> str:
    for unit in ("B", "K", "M", "G", "T"):
        if abs(n) < 1024:
            return f"{n:.0f}{unit}" if unit == "B" else f"{n:.1f}{unit}"
        n /= 1024
    return f"{n:.1f}P"


def _build_table(entries: list[dict]) -> Table:
    table = Table(box=box.SIMPLE, show_header=True, header_style="bold", pad_edge=False)
    table.add_column("mode", style="dim", no_wrap=True)
    table.add_column("size", justify="right", no_wrap=True)
    table.add_column("modified", style="dim", no_wrap=True)
    table.add_column("name", no_wrap=True)

    for e in sorted(entries, key=lambda e: (not e["is_dir"], e["name"].lower())):
        mtime = datetime.fromisoformat(e["mod_time"]).strftime("%b %d %H:%M")
        size = "-" if e["is_dir"] else _human_size(e["size"])

        if e["is_dir"]:
            name = f"[bold blue]{e['name']}/[/]"
        elif e.get("is_symlink"):
            name = f"[cyan]{e['name']}@[/]"
        else:
            name = e["name"]

        table.add_row(e["mode"], size, mtime, name)
    return table


def _ls_table_to_string(entries: list[dict], color: bool = True) -> str:
    console = Console(
        record=False,
        force_terminal=color,  # keep ANSI codes even though we're not attached to a real tty
        no_color=not color,
        width=100,  # fix a width since there's no real terminal to measure
    )
    table = _build_table(entries)
    with console.capture() as capture:
        console.print(table)
    return capture.get()


class LsCapability(BaseAgentCapability):
    name = "ls"
    description = (
        "List directory contents on the agent at the current working directory."
    )
    authors = {"Sekiun (github.com/not-sekiun)"}
    options = {
        SingleValueOption(
            name="path",
            description=(
                "The path to list the contents of. If not provided, the current "
                "working directory will be used."
            ),
            required=False,
            value_type=str,
            default_value=".",
        ),
        SingleValueOption(
            name="expand",
            description=(
                "Whether to expand environment variables in the provided path or not."
            ),
            required=False,
            value_type=bool,
            default_value=True,
        ),
    }
    mitre_attack_techniques = {"T1083"}

    async def on_execute(self):
        output = await self.recv_from_agent()
        if not output.success:
            return Failure(task_output_message=output)
        return Success(message=output.message + "\n" + _ls_table_to_string(output.data))
