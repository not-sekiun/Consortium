import asyncio
from argparse import ArgumentParser, Namespace, RawDescriptionHelpFormatter
from collections import defaultdict
from typing import Literal
from uuid import UUID

from rich.console import Group
from rich.live import Live
from rich.table import Table
from rich.text import Text

from consortium.api.exceptions import (
    RestAPIOperationError,
    WebsocketsAPIConnectionError,
)
from consortium.api.models.agent_models import AgentModel
from consortium.api.models.task_models import TaskModel, TaskSort
from consortium.api.rest import RestAPI
from consortium.client.models.context_models import ConnectedContext
from consortium.client.models.interpreter_signal_models import (
    ContinueSignal,
    InterpreterSignal,
)
from consortium.client.repl_interface.autocompletes import Autocomplete
from consortium.client.repl_interface.base_command import BaseConnectedCommand
from consortium.client.ui.console import console
from consortium.client.ui.formatters import (
    format_agent_task_status_string_with_color,
    format_argparse_epilog,
    format_datetime_as_human_readable_str,
    format_dict_as_single_line_key_value_string,
    format_list_as_multi_line_bulleted_string,
)
from consortium.client.ui.messages import (
    print_error,
    print_info,
    print_success,
    print_warning,
)
from consortium.client.ui.prompts import confirm_yes_no
from consortium.client.ui.tables import add_id_column, add_table_row, create_id_cell
from consortium.client.utils.commands.agent_tasks import (
    create_task_info_and_task_events_tables,
)
from consortium.client.utils.commands.arguments import (
    add_full_id_argument,
    add_limit_argument,
    add_search_argument,
    add_sort_arguments,
    get_sort_value,
    positive_int,
)
from consortium.client.utils.commands.channels import (
    ChannelAttachment,
    attach_to_channels,
)
from consortium.client.utils.commands.resource_ids import resolve_agent_id, resolve_id


class TaskCommand(BaseConnectedCommand):
    name = "task"
    description = "Manage agent tasks through its sub-commands"
    epilog = format_argparse_epilog(
        """
        Examples:
          task list
          task info 123e4567-e89b-12d3-a456-426614174000
          task watch 123e4567-e89b-12d3-a456-426614174000
          task attach 123e4567-e89b-12d3-a456-426614174000
          task cancel 123e4567-e89b-12d3-a456-426614174000
          task delete 123e4567-e89b-12d3-a456-426614174000

        Notes:
          Every sub-command carries its own help, for example:
            task info --help
        """,
    )
    group = "Agent Management Commands"
    autocompletes = {
        "list": Autocomplete.AGENT_ID,
        "info": Autocomplete.AGENT_TASK_ID,
        "watch": Autocomplete.AGENT_TASK_ID,
        "attach": Autocomplete.AGENT_TASK_ID,
        "cancel": Autocomplete.AGENT_TASK_ID,
        "delete": Autocomplete.AGENT_TASK_ID,
    }
    # Help and examples for `task list`, declared as class attributes so that the
    # interact agent interpreter's variant of this command can scope them to the agent
    # being interacted with without having to redeclare every sub-parser.
    list_help = "List all tasks, or a specific agent's tasks by its ID."
    list_agent_id_help = (
        "ID of the agent to list tasks for. If not provided, all tasks across all "
        "agents will be listed."
    )
    list_epilog = format_argparse_epilog(
        """
        Examples:
          task list  # If no filters are provided, list all tasks across all agents regardless of status.
          task list --search download --reverse --limit 10  # The 10 newest that match.
          task list --running --completed
            # Lists RUNNING plus terminal SUCCEEDED, FAILED, ERRORED, and CANCELLED tasks.
          task list 123e4567-e89b-12d3-a456-426614174000
        """,
    )

    def configure_parser(self, parser: ArgumentParser) -> None:
        subparsers = parser.add_subparsers(
            help="Available sub-commands", dest="sub_command", required=True
        )

        # list sub-command
        parser_list = subparsers.add_parser(
            "list",
            help=self.list_help,
            formatter_class=RawDescriptionHelpFormatter,
            epilog=self.list_epilog,
        )
        parser_list.add_argument(
            "agent_id",
            help=self.list_agent_id_help,
            type=str,
            nargs="?",
        )
        parser_list.add_argument(
            "-q",
            "--queued",
            help="List only tasks with status QUEUED.",
            action="store_true",
        )
        parser_list.add_argument(
            "-r",
            "--running",
            help="List only tasks with status RUNNING.",
            action="store_true",
        )
        parser_list.add_argument(
            "-c",
            "--completed",
            help=(
                "List only terminal tasks with status SUCCEEDED, FAILED, ERRORED, "
                "or CANCELLED."
            ),
            action="store_true",
        )
        add_full_id_argument(parser=parser_list)
        add_search_argument(parser=parser_list, searched_fields="command")
        add_sort_arguments(parser=parser_list, sort_type=TaskSort)
        add_limit_argument(parser=parser_list)

        # info sub-command
        parser_info = subparsers.add_parser(
            "info",
            help="Display information about an agent's task by its ID.",
            formatter_class=RawDescriptionHelpFormatter,
            epilog=format_argparse_epilog(
                """
                Examples:
                  task info 123e4567-e89b-12d3-a456-426614174000
                  task info 123e4567-e89b-12d3-a456-426614174000 --limit 20  # Show last 20 task events (tail)
                  task info 123e4567-e89b-12d3-a456-426614174000 --offset 0 --limit 5  # Show first 5 task events
                  task info 123e4567-e89b-12d3-a456-426614174000 --offset -5 --limit 10  # Show 10 task events starting from 5th from end
                  task info 123e4567-e89b-12d3-a456-426614174000 --raw  # Print task events as plain unformatted text (useful for copy-paste)
                  task info 123e4567-e89b-12d3-a456-426614174000 --raw --limit 50  # Print last 50 task events as plain text
                """,
            ),
        )
        parser_info.add_argument(
            "task_id",
            help="ID of the task to display information for.",
            type=str,
        )
        parser_info.add_argument(
            "-l",
            "--limit",
            help=(
                "Maximum number of task events to return. "
                "When specified without --offset, returns the last N entries (tail). "
                "Must be a positive integer. Default is 10."
            ),
            type=positive_int,
            default=None,
        )
        parser_info.add_argument(
            "-o",
            "--offset",
            help=(
                "Starting position in the task event log. Positive values start from "
                "the beginning, negative values offset from the end. "
                "If not specified, returns the tail (last N entries based on limit)."
            ),
            type=int,
            default=None,
        )
        parser_info.add_argument(
            "-r",
            "--raw",
            help=(
                "Print task events as plain unformatted text instead of a table. "
                "Each event message is printed on its own line. "
                "Useful for tasks that produce output intended to be copied or piped. "
                "The task info table and events summary are still displayed."
            ),
            action="store_true",
        )

        # watch sub-command
        parser_watch = subparsers.add_parser(
            "watch",
            help="Continuously watch a task until it completes.",
            formatter_class=RawDescriptionHelpFormatter,
            epilog=format_argparse_epilog(
                """
                Examples:
                  task watch 123e4567-e89b-12d3-a456-426614174000
                  task watch 123e4567-e89b-12d3-a456-426614174000 --interval 5
                  task watch 123e4567-e89b-12d3-a456-426614174000 --limit 20  # Show last 20 task events (tail)
                  task watch 123e4567-e89b-12d3-a456-426614174000 --offset 0 --limit 5  # Show first 5 task events
                  task watch 123e4567-e89b-12d3-a456-426614174000 --offset -5 --limit 10  # Show 10 task events starting from 5th from end
                """,
            ),
        )
        parser_watch.add_argument(
            "task_id",
            help="ID of the task to watch.",
            type=str,
        )
        parser_watch.add_argument(
            "--interval",
            "-i",
            help="Polling interval in seconds (defaults to 1 second).",
            type=float,
            default=1.0,
        )
        parser_watch.add_argument(
            "-l",
            "--limit",
            help=(
                "Maximum number of task events to return. "
                "When specified without --offset, returns the last N entries (tail). "
                "Must be a positive integer (defaults to 10 entries)."
            ),
            type=positive_int,
            default=None,
        )
        parser_watch.add_argument(
            "-o",
            "--offset",
            help=(
                "Starting position in the task event log. Positive values start from "
                "the beginning, negative values offset from the end. "
                "If not specified, returns the tail (last N entries based on limit)."
            ),
            type=int,
            default=None,
        )

        # attach sub-command
        parser_attach = subparsers.add_parser(
            "attach",
            help="Attach to a task's channels, printing what they send and sending "
            "what you type.",
            formatter_class=RawDescriptionHelpFormatter,
            epilog=format_argparse_epilog(
                """
                Examples:
                  task attach 123e4567-e89b-12d3-a456-426614174000
                  task attach 123e4567-e89b-12d3-a456-426614174000 --input stdin

                Notes:
                  Every channel the task's capability sends on is attached to. If
                  there are several, each line is prefixed with the channel's name.
                  Lines you enter are sent to the channel that takes input, each as one
                  message ending in a newline; a task with several such channels needs
                  --input to pick one. Ctrl-D ends that channel's input and goes on
                  showing the others, Ctrl-C detaches and leaves it open.
                  If the channel that takes input is a TERMINAL one, every key is sent
                  as you press it, Ctrl-C and Ctrl-D included, and Ctrl-] detaches.
                  Each channel attached to spends one websocket ticket, and tickets are
                  limited to 20 per minute.
                """,
            ),
        )
        parser_attach.add_argument(
            "task_id",
            help="ID of the task to attach to.",
            type=str,
        )
        parser_attach.add_argument(
            "-i",
            "--input",
            help="Name of the channel to send input to.",
            type=str,
            default=None,
        )

        # cancel sub-command
        parser_cancel = subparsers.add_parser(
            "cancel",
            help="Cancel a queued or running task by its ID.",
            formatter_class=RawDescriptionHelpFormatter,
            epilog=format_argparse_epilog(
                """
                Examples:
                  task cancel 123e4567-e89b-12d3-a456-426614174000

                Notes:
                  Only a QUEUED or RUNNING task can be cancelled. The task ends in the
                  CANCELLED state and can then be deleted.

                  Cancellation is server-side only:
                    - QUEUED: undelivered messages are discarded so the agent never
                      receives the task.
                    - RUNNING: the server stops waiting, discards any undelivered
                      messages, and unblocks later tasks. It cannot undo or interrupt
                      work the agent has already started; late results are dropped by
                      the server. A result produced before cancellation still stands.
                """,
            ),
        )
        parser_cancel.add_argument(
            "task_id",
            help="ID of the queued or running task to cancel.",
            type=str,
        )

        # delete sub-command
        parser_delete = subparsers.add_parser(
            "delete",
            help="Delete a finished task by its ID.",
            formatter_class=RawDescriptionHelpFormatter,
            epilog=format_argparse_epilog(
                """
                Examples:
                  task delete 123e4567-e89b-12d3-a456-426614174000

                Notes:
                  Only a finished task (SUCCEEDED, FAILED, ERRORED, or CANCELLED) can
                  be deleted. Cancel a QUEUED or RUNNING task first.
                """,
            ),
        )
        parser_delete.add_argument(
            "task_id",
            help="ID of the finished task to delete.",
            type=str,
        )

    @staticmethod
    async def _compute_agent_commands_to_required_arguments_map(
        agent: AgentModel,
    ) -> dict[str, list[str]]:
        supported = set(agent.supported_capabilities)
        return {
            agent_capability.name: [
                option_name
                for option_name, option in agent_capability.options.items()
                if option.required
            ]
            for agent_capability in agent.capabilities.values()
            if agent_capability.name in supported
        }

    _COMPLETED_TASK_STATES = frozenset({"SUCCEEDED", "FAILED", "ERRORED", "CANCELLED"})

    @classmethod
    async def _get_tasks_to_list(
        cls,
        rest_api: RestAPI,
        agent_id: str | None,
        parsed_args: Namespace,
    ) -> list[TaskModel]:
        sort = get_sort_value(parsed_args=parsed_args, sort_type=TaskSort)
        statuses: list[Literal["QUEUED", "RUNNING"]] = []
        if parsed_args.queued:
            statuses.append("QUEUED")
        if parsed_args.running:
            statuses.append("RUNNING")

        if not parsed_args.completed:
            tasks_by_id: dict[UUID, TaskModel] = {}
            # With neither flag, one request for tasks of any status.
            for status in statuses or [None]:
                for task in await rest_api.get_all_tasks(
                    agent_id=agent_id,
                    status=status,
                    search=parsed_args.search,
                    sort=sort,
                    limit=parsed_args.limit,
                ):
                    tasks_by_id[task.task_id] = task
            # The server can be asked for one status at a time, so the lists of two are
            # put in order here. Tasks can only be sorted by when they were created.
            return sorted(
                tasks_by_id.values(),
                key=lambda task: task.datetime_created,
                reverse=parsed_args.reverse,
            )[: parsed_args.limit]

        allowed_states = cls._COMPLETED_TASK_STATES.union(statuses)

        # Completed covers every terminal state, so fetch once, then filter and limit
        # locally.
        tasks = await rest_api.get_all_tasks(
            agent_id=agent_id,
            search=parsed_args.search,
            sort=sort,
        )
        return [task for task in tasks if task.status.state in allowed_states][
            : parsed_args.limit
        ]

    @staticmethod
    def _list_tasks(
        agent_id: str,
        agent_name: str,
        agent_tasks: list[TaskModel],
        commands_to_required_arguments_map: dict[str, list[str]] | None,
        full_id: bool,
    ) -> None:
        table = Table(
            title=Text(f"Tasks For '{agent_name}' ({agent_id})"),
            highlight=True,
        )
        add_id_column(table=table)
        table.add_column("Command")
        table.add_column("Required Arguments")
        table.add_column("Status")
        table.add_column("Datetime Started")
        for agent_task in agent_tasks:
            displayed_arguments = (
                agent_task.arguments
                if commands_to_required_arguments_map is None
                else {
                    name: value
                    for name, value in agent_task.arguments.items()
                    if name
                    in commands_to_required_arguments_map.get(agent_task.command, [])
                }
            )
            add_table_row(
                table,
                create_id_cell(resource_id=agent_task.task_id, full_id=full_id),
                str(agent_task.command),
                format_dict_as_single_line_key_value_string(
                    input_dict=displayed_arguments
                ),
                Text.from_markup(
                    format_agent_task_status_string_with_color(
                        status_str=agent_task.status.state,
                    ),
                    emoji=False,
                ),
                format_datetime_as_human_readable_str(
                    datetime_str=agent_task.datetime_started
                )
                if agent_task.datetime_started is not None
                else "N/A",
            )
        console.print(table, "")

    @staticmethod
    async def _display_task_info(
        rest_api: RestAPI,
        task_id: str,
        limit: int | None = None,
        offset: int | None = None,
        raw: bool = False,
    ) -> None:
        task = await rest_api.get_task(
            task_id=task_id,
            limit=limit,
            offset=offset,
        )

        task_info_table, task_events_table = create_task_info_and_task_events_tables(
            task=task
        )

        console.print(task_info_table, "")

        if raw:
            event_log = task.event_log
            entries = event_log.entries
            total_count = event_log.total_count
            console.print(
                f"Task Events (showing {len(entries)} of {total_count} entries)\n",
                highlight=False,
            )
            for entry in entries:
                print(entry.message)  # noqa: T201 - `--raw` asks for it unchanged
            console.print()
        else:
            console.print(task_events_table, "")

    @staticmethod
    async def _fetch_and_build_display(
        rest_api: RestAPI,
        task_id: str,
        limit: int | None = None,
        offset: int | None = None,
    ) -> tuple[Group, str]:
        task = await rest_api.get_task(
            task_id=task_id,
            limit=limit,
            offset=offset,
        )

        task_info_table, task_events_table = create_task_info_and_task_events_tables(
            task=task
        )
        display = Group(task_info_table, "", task_events_table, "")

        return display, task.status.state

    async def _handle_list_sub_command(
        self,
        parsed_args: Namespace,
        context: ConnectedContext,
    ) -> InterpreterSignal:
        rest_api = context.client_session.rest_api

        if parsed_args.agent_id is None:
            other_agents_name = "Disconnected / Historical Agent"
            try:
                all_agents = await rest_api.get_all_agents()
            except RestAPIOperationError as exc:
                if exc.status_code != 403:
                    raise
                # Reading tasks does not take the permission to read their agents.
                all_agents = []
                other_agents_name = "Unknown Agent"
            all_tasks = await self._get_tasks_to_list(
                rest_api=rest_api,
                agent_id=None,
                parsed_args=parsed_args,
            )
            if not all_agents and not all_tasks:
                print_info("No tasks to list.")
                return ContinueSignal()

            tasks_by_agent_id: dict[str, list[TaskModel]] = defaultdict(list)
            for task in all_tasks:
                # Task agent IDs are UUIDs; agent IDs are strings.
                tasks_by_agent_id[str(task.agent_id)].append(task)

            agents_with_no_tasks = []
            for agent in all_agents:
                agent_tasks = tasks_by_agent_id.pop(agent.agent_id, [])
                if not agent_tasks:
                    agents_with_no_tasks.append(f"'{agent.name}' ({agent.agent_id})")
                else:
                    commands_to_required_arguments_map = (
                        await self._compute_agent_commands_to_required_arguments_map(
                            agent=agent,
                        )
                    )
                    self._list_tasks(
                        agent_id=agent.agent_id,
                        agent_name=agent.name,
                        agent_tasks=agent_tasks,
                        commands_to_required_arguments_map=commands_to_required_arguments_map,
                        full_id=parsed_args.full_id,
                    )

            # Also display tasks whose owning agents were removed, belonged to a previous
            # server lifetime or cannot be read by this user.
            for other_agent_id, other_tasks in tasks_by_agent_id.items():
                self._list_tasks(
                    agent_id=other_agent_id,
                    agent_name=other_agents_name,
                    agent_tasks=other_tasks,
                    commands_to_required_arguments_map=None,
                    full_id=parsed_args.full_id,
                )

            # When a limit cut the tasks, an agent with none shown may still have some.
            if agents_with_no_tasks and (parsed_args.limit is None or not all_tasks):
                print_info(
                    "No tasks found for the following agents with the specified "
                    "filters:\n"
                    + format_list_as_multi_line_bulleted_string(
                        input_list=agents_with_no_tasks
                    )
                )
        else:
            try:
                agent = await rest_api.get_agent(agent_id=parsed_args.agent_id)
            except RestAPIOperationError as exc:
                if exc.status_code not in (403, 404):
                    raise
                agent = None
                # Reading tasks does not take the permission to read their agent.
                agent_name = (
                    "Unknown Agent"
                    if exc.status_code == 403
                    else "Disconnected / Historical Agent"
                )

            if agent is not None:
                commands_to_required_arguments_map = (
                    await self._compute_agent_commands_to_required_arguments_map(
                        agent=agent,
                    )
                )
                agent_tasks = await self._get_tasks_to_list(
                    rest_api=rest_api,
                    agent_id=agent.agent_id,
                    parsed_args=parsed_args,
                )
                self._list_tasks(
                    agent_id=agent.agent_id,
                    agent_name=agent.name,
                    agent_tasks=agent_tasks,
                    commands_to_required_arguments_map=commands_to_required_arguments_map,
                    full_id=parsed_args.full_id,
                )
            else:
                agent_tasks = await self._get_tasks_to_list(
                    rest_api=rest_api,
                    agent_id=parsed_args.agent_id,
                    parsed_args=parsed_args,
                )
                if not agent_tasks:
                    print_info(
                        f"No tasks found for agent '{parsed_args.agent_id}' with the "
                        "specified filters."
                    )
                    return ContinueSignal()
                self._list_tasks(
                    agent_id=parsed_args.agent_id,
                    agent_name=agent_name,
                    agent_tasks=agent_tasks,
                    commands_to_required_arguments_map=None,
                    full_id=parsed_args.full_id,
                )

        return ContinueSignal()

    async def _handle_info_sub_command(
        self,
        parsed_args: Namespace,
        context: ConnectedContext,
    ) -> InterpreterSignal:
        await self._display_task_info(
            rest_api=context.client_session.rest_api,
            task_id=parsed_args.task_id,
            limit=parsed_args.limit,
            offset=parsed_args.offset,
            raw=parsed_args.raw,
        )

        return ContinueSignal()

    async def _handle_watch_sub_command(
        self,
        parsed_args: Namespace,
        context: ConnectedContext,
    ) -> InterpreterSignal:
        rest_api = context.client_session.rest_api
        task_id = parsed_args.task_id
        interval = parsed_args.interval
        limit = parsed_args.limit
        offset = parsed_args.offset

        if limit and limit > 100:
            print_warning(
                f"Displaying {limit} log entries (> 100) may cause "
                f"[bold red]performance issues[/] during live updates for the server and client.",
                markup=True,
            )
            if not await confirm_yes_no("Continue anyway? [y/N]: "):
                print_info("Watch cancelled.")
                return ContinueSignal()
        else:
            # Ensure limit has a default value even if not explicitly set
            limit = limit or 10

        if interval <= 0:
            print_warning("Polling interval must be a positive number. Using 1 second.")
            interval = 1.0
        elif interval < 0.5:
            print_warning(
                "Polling interval's that are too low (< 0.5s) may cause "
                "performance issues."
            )

        # Initial fetch
        display, status = await self._fetch_and_build_display(
            rest_api=rest_api,
            task_id=task_id,
            limit=limit,
            offset=offset,
        )

        if status in self._COMPLETED_TASK_STATES:
            print_info("Task is already completed. Displaying final status:\n")
            console.print(display)
        else:
            print_info(f"Watching task: {task_id}")
            print_info(f"Polling interval: {interval} seconds")
            print_info("Press CTRL-C at any time to stop watching\n")

            with Live(
                display, console=console, refresh_per_second=1 / interval
            ) as live:
                while True:
                    if status in self._COMPLETED_TASK_STATES:
                        print_info("Task completed. Stopping watch.")
                        break

                    await asyncio.sleep(interval)

                    display, status = await self._fetch_and_build_display(
                        rest_api=rest_api,
                        task_id=task_id,
                        limit=limit,
                        offset=offset,
                    )
                    live.update(display)

        return ContinueSignal()

    @staticmethod
    async def _handle_attach_sub_command(
        parsed_args: Namespace,
        context: ConnectedContext,
    ) -> InterpreterSignal:
        rest_api = context.client_session.rest_api
        task = await rest_api.get_task(task_id=parsed_args.task_id)
        if not task.channels:
            print_info(f"Task '{task.task_id}' has no channels.")
            return ContinueSignal()

        attachments_by_name = {
            name: ChannelAttachment(
                name=name,
                channel_id=str(channel.channel_id),
                direction=channel.direction,
                content_type=channel.content_type,
            )
            for name, channel in task.channels.items()
        }
        input_names = [
            name
            for name, attachment in attachments_by_name.items()
            if attachment.direction.has_inbound
        ]
        if parsed_args.input is not None:
            if parsed_args.input not in input_names:
                print_error(
                    f"Task '{task.task_id}' has no channel named '{parsed_args.input}' "
                    "that takes input. Channels that do: "
                    + (", ".join(input_names) or "none")
                )
                return ContinueSignal()
            input_name = parsed_args.input
        elif len(input_names) > 1:
            print_error(
                f"Task '{task.task_id}' has several channels that take input. Pick one "
                "with --input: " + ", ".join(input_names)
            )
            return ContinueSignal()
        else:
            input_name = input_names[0] if input_names else None

        input_attachment = (
            None if input_name is None else attachments_by_name[input_name]
        )
        # Input channels other than the chosen one are left free for another peer.
        attachments = [
            attachment
            for attachment in attachments_by_name.values()
            if attachment.direction.has_outbound or attachment == input_attachment
        ]
        try:
            await attach_to_channels(
                rest_api=rest_api,
                attachments=attachments,
                input_attachment=input_attachment,
                save_file=None,
            )
        # Raised out of a command, a connection error would be taken for the session's
        # events websocket failing and end the session.
        except WebsocketsAPIConnectionError as exc:
            print_error(str(exc))
        return ContinueSignal()

    @staticmethod
    async def _handle_cancel_sub_command(
        parsed_args: Namespace,
        context: ConnectedContext,
    ) -> InterpreterSignal:
        rest_api = context.client_session.rest_api
        task_id = parsed_args.task_id

        await rest_api.cancel_task(task_id=task_id)
        # The server accepts the request (202) and the task ends shortly after; a result
        # its capability produced first still wins, so this is acceptance, not a
        # confirmed CANCELLED state.
        print_success(
            f"Requested cancellation of task '{task_id}'. "
            "Check its status to see the final outcome."
        )

        return ContinueSignal()

    @staticmethod
    async def _handle_delete_sub_command(
        parsed_args: Namespace,
        context: ConnectedContext,
    ) -> InterpreterSignal:
        rest_api = context.client_session.rest_api
        task_id = parsed_args.task_id

        await rest_api.delete_task(task_id=task_id)
        print_success(f"Deleted task '{task_id}'")

        return ContinueSignal()

    async def run(
        self,
        context: ConnectedContext,
    ) -> InterpreterSignal:
        parsed_args = context.parsed_args
        rest_api = context.client_session.rest_api

        if parsed_args.sub_command == "list":
            if parsed_args.agent_id is not None:
                agent_id = await resolve_agent_id(
                    rest_api=rest_api, typed_id=parsed_args.agent_id
                )
                if agent_id is None:
                    print_info(
                        "To list the tasks of an agent that was deleted, give its whole ID."
                    )
                    return ContinueSignal()
                parsed_args.agent_id = agent_id
        else:
            task_id = await resolve_id(
                typed_id=parsed_args.task_id,
                list_method=rest_api.get_all_tasks,
                id_field="task_id",
                kind="task",
            )
            if task_id is None:
                return ContinueSignal()
            parsed_args.task_id = task_id

        match parsed_args.sub_command:
            case "list":
                return await self._handle_list_sub_command(
                    parsed_args=parsed_args,
                    context=context,
                )
            case "info":
                return await self._handle_info_sub_command(
                    parsed_args=parsed_args,
                    context=context,
                )
            case "watch":
                return await self._handle_watch_sub_command(
                    parsed_args=parsed_args,
                    context=context,
                )
            case "attach":
                return await self._handle_attach_sub_command(
                    parsed_args=parsed_args,
                    context=context,
                )
            case "cancel":
                return await self._handle_cancel_sub_command(
                    parsed_args=parsed_args,
                    context=context,
                )
            case "delete":
                return await self._handle_delete_sub_command(
                    parsed_args=parsed_args,
                    context=context,
                )
            case _:
                raise AssertionError(
                    f"Unknown task sub-command '{parsed_args.sub_command}'",
                )
