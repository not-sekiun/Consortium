from argparse import ArgumentParser

from consortium.api.models.agent_models import AgentSort
from consortium.client.models.context_models import ConnectedContext
from consortium.client.models.interpreter_signal_models import (
    ContinueSignal,
    InterpreterSignal,
)
from consortium.client.repl_interface.base_command import BaseConnectedCommand
from consortium.client.ui.formatters import format_argparse_epilog
from consortium.client.utils.commands.agents import display_all_agents
from consortium.client.utils.commands.arguments import (
    add_full_id_argument,
    add_limit_argument,
    add_search_argument,
    add_sort_arguments,
    get_sort_value,
)


class AgentListCommand(BaseConnectedCommand):
    name = "list"
    description = "List all agents along with their essential information"
    epilog = format_argparse_epilog(
        """
        Examples:
          list
          list --search test --sort datetime_last_checked_in --reverse --limit 20
        """,
    )
    group = "Agent Management Commands"

    def configure_parser(self, parser: ArgumentParser) -> None:
        add_full_id_argument(parser=parser)
        add_search_argument(
            parser=parser,
            searched_fields="name, description, hostname, user, remote IP or local IP",
        )
        add_sort_arguments(parser=parser, sort_type=AgentSort)
        add_limit_argument(parser=parser)

    async def run(
        self,
        context: ConnectedContext,
    ) -> InterpreterSignal:
        rest_api = context.client_session.rest_api

        display_all_agents(
            all_agents=await rest_api.get_all_agents(
                search=context.parsed_args.search,
                sort=get_sort_value(
                    parsed_args=context.parsed_args, sort_type=AgentSort
                ),
                limit=context.parsed_args.limit,
            ),
            full_id=context.parsed_args.full_id,
        )

        return ContinueSignal()
