from pydantic import JsonValue
from rich import box
from rich.console import Console
from rich.table import Table
from rich.text import Text

from consortium.framework.agents import (
    BaseAgentCapability,
    Failure,
    OpSec,
    Success,
    SupportedOS,
    TaskLaunchMessageModel,
)
from consortium.framework.options import SingleValueOption


def _build_table(processes: list[dict]) -> Table:
    table = Table(
        box=box.SIMPLE,
        show_header=True,
        show_edge=False,
        pad_edge=False,
    )
    table.add_column("pid", justify="right", no_wrap=True)
    table.add_column("ppid", justify="right", no_wrap=True)
    table.add_column("name", no_wrap=True)

    for process in sorted(processes, key=lambda proc: proc["pid"]):
        table.add_row(
            str(process["pid"]),
            str(process["ppid"]),
            Text(process["name"]),
        )
    return table


def _ps_table_to_string(processes: list[dict]) -> str:
    console = Console(
        force_terminal=False,
        no_color=True,
        highlight=False,
        width=10_000,
    )
    table = _build_table(processes)
    with console.capture() as capture:
        console.print(table)
    return capture.get().rstrip("\n")


class PsCapability(BaseAgentCapability):
    name = "ps"
    description = "List running processes on the agent"
    authors = {"Sekiun (github.com/not-sekiun)"}
    supported_oses = SupportedOS.DESKTOP
    options = {
        SingleValueOption(
            name="name",
            description=(
                "Optional case-insensitive substring filter to match against "
                "process names."
            ),
            required=False,
            value_type=str,
            minimum_length=1,
        ),
    }
    mitre_attack_techniques = {"T1057"}
    opsec_level = OpSec.LOW(
        reason=(
            "Enumerates running processes using in-process native OS APIs "
            "without spawning a subprocess."
        )
    )

    async def on_launch(
        self, task_launch_message: TaskLaunchMessageModel
    ) -> TaskLaunchMessageModel:
        # Remove `name` before sending — filtering is performed handler-side.
        task_launch_message.arguments.pop("name", None)
        return task_launch_message

    async def on_execute(self):
        output = await self.recv_from_agent()
        if not output.success:
            return Failure(task_output_message=output)
        raw_processes = output.data.get("processes")
        if not isinstance(raw_processes, list):
            return Failure(
                task_output_message=output,
                message="Agent returned a malformed process list.",
            )
        processes: list[dict] = []
        for proc in raw_processes:
            if (
                not isinstance(proc, dict)
                or not isinstance(proc.get("pid"), int)
                or isinstance(proc.get("pid"), bool)
                or not isinstance(proc.get("ppid"), int)
                or isinstance(proc.get("ppid"), bool)
                or not isinstance(proc.get("name"), str)
            ):
                return Failure(
                    task_output_message=output,
                    message="Agent returned a malformed process list.",
                )
            processes.append(proc)

        assert self.task_launch_message is not None
        name_filter = self.task_launch_message.arguments["name"]
        if isinstance(name_filter, str):
            total = len(processes)
            needle = name_filter.lower()
            processes = [proc for proc in processes if needle in proc["name"].lower()]
            summary = (
                f"Matched {len(processes)} of {total} process(es) "
                f"matching '{name_filter}'."
            )
            filtered_data: list[JsonValue] = list(processes)
            return Success(
                message=summary + "\n\n" + _ps_table_to_string(processes),
                data={**output.data, "processes": filtered_data},
            )

        return Success(
            task_output_message=output,
            message=output.message + "\n\n" + _ps_table_to_string(processes),
        )
