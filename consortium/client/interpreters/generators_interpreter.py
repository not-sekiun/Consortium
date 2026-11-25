from typing import TYPE_CHECKING

from prompt_toolkit import ANSI, HTML

from consortium.client.commands.core_commands import CORE_COMMANDS
from consortium.client.commands.generators_interpreter_commands import (
    GENERATORS_INTERPRETER_COMMANDS,
)
from consortium.client.models.interpreter_context_models import BaseInterpreterContext
from consortium.client.repl_interface.base_command import BaseCommand
from consortium.client.repl_interface.base_interpreter import (
    BaseConnectedInterpreter,
)
from consortium.client.repl_interface.completion_store import CompletionCollection
from consortium.client.utils.agent_generator_command_utils import (
    display_all_agent_generators,
)
from consortium.client.utils.agent_template_command_utils import (
    display_all_agent_templates,
)

if TYPE_CHECKING:
    from consortium.client.client_session import ClientSession

COMBINED_GENERATORS_INTERPRETER_CORE_COMMANDS = [
    command for command in CORE_COMMANDS if command.name != "generators"
] + GENERATORS_INTERPRETER_COMMANDS


class GeneratorsInterpreter(BaseConnectedInterpreter):
    completion_collections = BaseConnectedInterpreter.completion_collections + (
        CompletionCollection.AGENT_GENERATORS,
        CompletionCollection.AGENT_TEMPLATES,
    )

    def __init__(
        self,
        client_session: ClientSession,
        interpreter_context: BaseInterpreterContext,
        prompt: str | ANSI | HTML | list[tuple[str, str]] | None = None,
        commands: list[BaseCommand] | None = None,
    ):
        if prompt is None:
            prompt = HTML(
                "<b>Consortium (<ansigreen>Generators</ansigreen>)\n> </b>",
            )
        if commands is None:
            commands = COMBINED_GENERATORS_INTERPRETER_CORE_COMMANDS

        super().__init__(
            prompt=prompt,
            commands=commands,
            client_session=client_session,
            interpreter_context=interpreter_context,
        )

    async def on_enter(self) -> None:
        all_agent_generators = (
            await self.client_session.rest_api.get_all_agent_generators()
        )
        all_agent_templates = (
            await self.client_session.rest_api.get_all_agent_templates()
        )
        display_all_agent_generators(all_agent_generators=all_agent_generators)
        display_all_agent_templates(all_agent_templates=all_agent_templates)
