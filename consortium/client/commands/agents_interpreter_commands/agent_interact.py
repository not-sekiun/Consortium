from argparse import ArgumentParser

from consortium.client.models.context_models import ConnectedContext
from consortium.client.models.interpreter_signal_models import (
    ContinueSignal,
    InterpreterSignal,
    SwitchInteractAgentInterpreterSignal,
)
from consortium.client.repl_interface.autocompletes import Autocomplete
from consortium.client.repl_interface.base_command import BaseConnectedCommand
from consortium.client.ui.formatters import format_argparse_epilog
from consortium.client.ui.messages import print_success
from consortium.client.utils.commands.resource_ids import resolve_agent_id


class AgentInteractCommand(BaseConnectedCommand):
    name = "interact"
    description = "Interact with an agent by its ID"
    epilog = format_argparse_epilog(
        """
        Examples:
          interact 123e4567-e89b-12d3-a456-426614174000
        """,
    )
    group = "Agent Management Commands"
    autocompletes = Autocomplete.AGENT_ID

    def configure_parser(self, parser: ArgumentParser) -> None:
        parser.add_argument(
            "agent_id",
            help="ID of the agent to interact with.",
            nargs=1,
            default=None,
        )

    async def run(
        self,
        context: ConnectedContext,
    ) -> InterpreterSignal:
        parsed_args = context.parsed_args
        rest_api = context.client_session.rest_api

        agent_id = await resolve_agent_id(
            rest_api=rest_api, typed_id=parsed_args.agent_id[0]
        )
        if agent_id is None:
            return ContinueSignal()

        agent = await rest_api.get_agent(agent_id=agent_id)
        print_success(f"Interacting with agent: '{agent.name}' ({agent.agent_id})")
        return SwitchInteractAgentInterpreterSignal(
            agent=agent,
        )
