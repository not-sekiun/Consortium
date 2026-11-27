from argparse import Namespace
from copy import deepcopy
from typing import TYPE_CHECKING

from prompt_toolkit import HTML
from pydantic import JsonValue

from consortium.client.commands.core_commands import ListenersCommand
from consortium.client.commands.use_listener_template_interpreter_commands import (
    USE_LISTENER_TEMPLATE_INTERPRETER_COMMANDS,
)
from consortium.client.interpreters.listeners_interpreter import (
    COMBINED_LISTENERS_INTERPRETER_CORE_COMMANDS,
)
from consortium.client.models.context_models import UseListenerTemplateContext
from consortium.client.models.repl_state_model import ReplState
from consortium.client.repl_interface.autocompletes import (
    Autocomplete,
    AutocompleteResolutionValue,
)
from consortium.client.repl_interface.base_interpreter import (
    BaseConnectedInterpreter,
)
from consortium.client.repl_interface.parser import ParsedCommand

if TYPE_CHECKING:
    from consortium.client.client_session import ClientSession


class UseListenerTemplateInterpreter(BaseConnectedInterpreter):
    def __init__(
        self,
        client_session: ClientSession,
        repl_state: ReplState,
        listener_template: dict[str, JsonValue],
    ):
        self.listener_template = listener_template
        # Add a "value" key to the options to store the current value of the
        # option.
        for option in listener_template["options"].values():
            # While technically not necessary since setting current_value overwrites the
            # value in that key, it's good practice to make a deep copy of the
            # default_value key.
            option["value"] = deepcopy(option["default_value"])
        super().__init__(
            prompt=HTML(
                "<b>Consortium (<ansiblue>Listeners</ansiblue>: "
                "<ansiblue>{name} ({listener_template_id})</ansiblue>)\n> </b>",
            ).format(
                name=listener_template["name"],
                listener_template_id=listener_template["listener_template_id"],
            ),
            commands=(
                *(
                    command
                    for command in COMBINED_LISTENERS_INTERPRETER_CORE_COMMANDS
                    if command.name not in ("template", "use")
                ),
                *USE_LISTENER_TEMPLATE_INTERPRETER_COMMANDS,
                # Add back in the listeners command since it's removed in the
                # LISTENERS_INTERPRETER_COMMANDS command list. This allows us to switch
                # out of the context of this specific listener template.
                ListenersCommand,
            ),
            client_session=client_session,
            repl_state=repl_state,
        )

    def _build_command_context(
        self, parsed_command: ParsedCommand, parsed_args: Namespace
    ) -> UseListenerTemplateContext:
        return UseListenerTemplateContext(
            command=parsed_command.command,
            arguments=parsed_command.arguments,
            parsed_args=parsed_args,
            raw_input=parsed_command.raw_input,
            client_session=self.client_session,
            repl_state=self.repl_state,
            listener_template=self.listener_template,
        )

    async def resolve_autocomplete(
        self, sentinel: Autocomplete
    ) -> AutocompleteResolutionValue:
        if sentinel is Autocomplete.TEMPLATE_OPTION:
            return tuple(self.listener_template["options"])
        return await super().resolve_autocomplete(sentinel)
