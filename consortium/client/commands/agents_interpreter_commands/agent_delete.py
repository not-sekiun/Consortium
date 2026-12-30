from argparse import ArgumentParser

from prompt_toolkit import HTML

from consortium.client.models.context_models import ConnectedContext
from consortium.client.models.interpreter_signal_models import (
    ContinueSignal,
    InterpreterSignal,
)
from consortium.client.repl_interface.autocompletes import Autocomplete
from consortium.client.repl_interface.base_command import BaseConnectedCommand
from consortium.client.ui.formatters import format_argparse_epilog
from consortium.client.ui.messages import print_success, print_warning
from consortium.client.ui.prompts import confirm_yes_no
from consortium.client.utils.commands.arguments import add_yes_argument
from consortium.client.utils.commands.resource_ids import resolve_agent_id


class AgentDeleteCommand(BaseConnectedCommand):
    name = "delete"
    description = "Delete an agent by its ID"
    epilog = format_argparse_epilog(
        """
        Examples:
          delete 123e4567-e89b-12d3-a456-426614174000
          delete --yes 123e4567-e89b-12d3-a456-426614174000
        """,
    )
    group = "Agent Management Commands"
    autocompletes = Autocomplete.AGENT_ID

    def configure_parser(self, parser: ArgumentParser) -> None:
        parser.add_argument(
            "agent_id",
            help="ID of the agent to delete.",
            nargs=1,
        )
        add_yes_argument(parser)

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

        # If the agent does not exist, a RestAPIError is raised and caught by the
        # outer try-except block.
        agent = await rest_api.get_agent(agent_id)

        # Deleting an active agent removes an agent that is still checking in, so
        # warn the operator and require an explicit confirmation before proceeding.
        if agent.status == "ACTIVE":
            print_warning(
                f"Agent '{agent.name}' ({agent.agent_id}) is currently ACTIVE.",
            )
            confirmed = parsed_args.yes or await confirm_yes_no(
                HTML(
                    "Are you sure you want to delete this agent? It is still "
                    "checking in and deleting it will make it "
                    "<b><ansired>unmanageable</ansired></b> until it "
                    "re-registers (y/N): ",
                )
            )
            if not confirmed:
                return ContinueSignal()

        await rest_api.delete_agent(
            agent_id=agent_id,
        )
        print_success(
            f"Deleted agent: '{agent.name}' ({agent.agent_id})",
        )

        return ContinueSignal()
