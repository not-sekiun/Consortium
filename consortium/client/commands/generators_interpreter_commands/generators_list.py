from argparse import ArgumentParser

from consortium.api.models.agent_generator_models import AgentGeneratorSort
from consortium.client.models.context_models import ConnectedContext
from consortium.client.models.interpreter_signal_models import (
    ContinueSignal,
    InterpreterSignal,
)
from consortium.client.repl_interface.base_command import (
    BaseConnectedCommand,
)
from consortium.client.ui.formatters import format_argparse_epilog
from consortium.client.utils.commands.agent_generators import (
    display_all_agent_generators,
)
from consortium.client.utils.commands.arguments import (
    add_full_id_argument,
    add_limit_argument,
    add_search_argument,
    add_sort_arguments,
    get_sort_value,
)


class GeneratorListCommand(BaseConnectedCommand):
    name = "list"
    description = "List all agent generators along with their essential information"
    epilog = format_argparse_epilog(
        """
        Examples:
          list
          list --search test --sort name --reverse --limit 20
        """,
    )
    group = "Agent Generator Management Commands"

    def configure_parser(self, parser: ArgumentParser) -> None:
        add_full_id_argument(parser=parser)
        add_search_argument(parser=parser, searched_fields="name or description")
        add_sort_arguments(parser=parser, sort_type=AgentGeneratorSort)
        add_limit_argument(parser=parser)

    async def run(
        self,
        context: ConnectedContext,
    ) -> InterpreterSignal:
        rest_api = context.client_session.rest_api

        display_all_agent_generators(
            all_agent_generators=await rest_api.get_all_agent_generators(
                search=context.parsed_args.search,
                sort=get_sort_value(
                    parsed_args=context.parsed_args, sort_type=AgentGeneratorSort
                ),
                limit=context.parsed_args.limit,
            ),
            full_id=context.parsed_args.full_id,
        )

        return ContinueSignal()
