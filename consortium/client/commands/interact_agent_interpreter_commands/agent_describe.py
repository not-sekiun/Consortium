from argparse import ArgumentParser

from consortium.client.models.context_models import InteractAgentContext
from consortium.client.models.interpreter_signal_models import (
    ContinueSignal,
    InterpreterSignal,
)
from consortium.client.repl_interface.autocompletes import Autocomplete
from consortium.client.repl_interface.base_command import BaseConnectedCommand
from consortium.client.ui.formatters import format_argparse_epilog
from consortium.client.utils.commands.agents import describe_agent
from consortium.client.utils.commands.resource_ids import resolve_agent_id


# Paired with `rename`: both act on an agent that already exists.
class AgentDescribeCommand(BaseConnectedCommand[InteractAgentContext]):
    name = "describe"
    description = (
        "Set the description of the current agent, or a specific agent by its ID"
    )
    epilog = format_argparse_epilog(
        """
        Examples:
          describe "New description"
          describe 123e4567-e89b-12d3-a456-426614174000 "New description"
        """,
    )
    group = "Agent Management Commands"
    autocompletes = Autocomplete.AGENT_ID

    def configure_parser(self, parser: ArgumentParser) -> None:
        parser.add_argument(
            "agent_id",
            help=(
                "ID of the agent whose description should be changed (defaults to the "
                "current agent being interacted with if not provided)."
            ),
            nargs="?",
        )
        parser.add_argument(
            "description",
            help="New description for the agent.",
            nargs=1,
        )

    async def run(self, context: InteractAgentContext) -> InterpreterSignal:
        parsed_args = context.parsed_args
        rest_api = context.client_session.rest_api

        agent_id = context.agent.agent_id
        if parsed_args.agent_id:
            agent_id = await resolve_agent_id(
                rest_api=rest_api, typed_id=parsed_args.agent_id
            )
            if agent_id is None:
                return ContinueSignal()

        await describe_agent(
            rest_api=rest_api,
            agent_id=agent_id,
            description=parsed_args.description[0],
        )

        return ContinueSignal()
