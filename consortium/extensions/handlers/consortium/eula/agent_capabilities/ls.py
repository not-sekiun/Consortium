from datetime import datetime

from rich import box
from rich.console import Console
from rich.table import Table
from rich.text import Text

from consortium.framework.agents import BaseAgentCapability, Failure, OpSec, Success
from consortium.framework.options import SingleValueOption


def _human_size(n: int) -> str:
    for unit in ("B", "K", "M", "G", "T"):
        if abs(n) < 1024:
            return f"{n:.0f}{unit}" if unit == "B" else f"{n:.1f}{unit}"
        n /= 1024
    return f"{n:.1f}P"


def _build_table(entries: list[dict]) -> Table:
    table = Table(
        box=box.SIMPLE,
        show_header=True,
        show_edge=False,
        pad_edge=False,
    )
    table.add_column("mode", no_wrap=True)
    table.add_column("size", justify="right", no_wrap=True)
    table.add_column("modified", no_wrap=True)
    table.add_column("name", no_wrap=True)

    for e in sorted(entries, key=lambda e: (not e["is_dir"], e["name"].lower())):
        mtime = datetime.fromisoformat(e["mod_time"]).strftime("%b %d %H:%M")
        size = "-" if e["is_dir"] else _human_size(e["size"])

        if e["is_dir"]:
            name = f"{e['name']}/"
        elif e.get("is_symlink"):
            name = f"{e['name']}@"
        else:
            name = e["name"]

        table.add_row(e["mode"], size, mtime, Text(name))
    return table


def _ls_table_to_string(entries: list[dict]) -> str:
    console = Console(
        force_terminal=False,
        no_color=True,
        highlight=False,
        width=10_000,
    )
    table = _build_table(entries)
    with console.capture() as capture:
        console.print(table)
    return capture.get().rstrip("\n")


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
    opsec_level = OpSec.LOW(
        reason="Enumerates directory entries using in-process native filesystem APIs."
    )

    async def on_execute(self):
        output = await self.recv_from_agent()
        if not output.success:
            return Failure(task_output_message=output)
        return Success(
            message=output.message
            + "\n\n"
            + _ls_table_to_string(output.data["entries"])
        )
