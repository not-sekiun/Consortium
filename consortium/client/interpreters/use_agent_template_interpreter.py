from argparse import Namespace
from typing import TYPE_CHECKING

from prompt_toolkit import HTML
from prompt_toolkit.application import get_app
from prompt_toolkit.formatted_text.html import html_escape

from consortium.api.models.agent_template_models import AgentTemplateModel
from consortium.client.commands.core_commands import GeneratorsCommand
from consortium.client.commands.use_agent_template_interpreter_commands import (
    USE_AGENT_TEMPLATE_INTERPRETER_COMMANDS,
)
from consortium.client.interpreters.generators_interpreter import (
    COMBINED_GENERATORS_INTERPRETER_CORE_COMMANDS,
)
from consortium.client.models.context_models import UseAgentTemplateContext
from consortium.client.models.repl_state_model import ReplState
from consortium.client.models.template_models import TemplateInUse
from consortium.client.repl_interface.autocompletes import (
    Autocomplete,
    AutocompleteResolutionValue,
)
from consortium.client.repl_interface.base_interpreter import (
    BaseConnectedInterpreter,
)
from consortium.client.repl_interface.parser import ParsedCommand
from consortium.client.ui.options.completion import (
    option_completions,
    option_toolbar_hint,
)
from consortium.client.ui.prompts import create_prompt
from consortium.terminal.text import escape_text

if TYPE_CHECKING:
    from consortium.client.client_session import ClientSession


class UseAgentTemplateInterpreter(BaseConnectedInterpreter):
    def __init__(
        self,
        client_session: ClientSession,
        repl_state: ReplState,
        agent_template: AgentTemplateModel,
    ):
        self.agent_template = TemplateInUse.from_agent_template(agent_template)
        super().__init__(
            prompt=create_prompt(
                location="<ansigreen>Generators</ansigreen>: "
                "<ansigreen>'{name}' ({agent_template_id})</ansigreen>"
            ).format(
                name=escape_text(agent_template.name),
                agent_template_id=agent_template.agent_template_id,
            ),
            commands=(
                *(
                    command
                    for command in COMBINED_GENERATORS_INTERPRETER_CORE_COMMANDS
                    if command.name not in ("template", "use")
                ),
                *USE_AGENT_TEMPLATE_INTERPRETER_COMMANDS,
                # Add back in the generators command since it's removed in the
                # GENERATORS_INTERPRETER_COMMANDS command list. This allows us to
                # switch out of the context of this specific agent template.
                GeneratorsCommand,
            ),
            client_session=client_session,
            repl_state=repl_state,
        )

    def _build_command_context(
        self, parsed_command: ParsedCommand, parsed_args: Namespace
    ) -> UseAgentTemplateContext:
        return UseAgentTemplateContext(
            command=parsed_command.command,
            arguments=parsed_command.arguments,
            parsed_args=parsed_args,
            raw_input=parsed_command.raw_input,
            client_session=self.client_session,
            repl_state=self.repl_state,
            agent_template=self.agent_template,
        )

    async def resolve_autocomplete(
        self, sentinel: Autocomplete
    ) -> AutocompleteResolutionValue:
        if sentinel is Autocomplete.TEMPLATE_OPTION:
            return tuple(self.agent_template.options)
        if sentinel is Autocomplete.TEMPLATE_OPTION_WITH_VALUES:
            return option_completions(self.agent_template)
        return await super().resolve_autocomplete(sentinel)

    def _get_bottom_toolbar(self) -> HTML:
        toolbar = super()._get_bottom_toolbar()
        hint = option_toolbar_hint(
            template=self.agent_template, text=get_app().current_buffer.text
        )
        if hint is None:
            return toolbar
        return HTML(f"{toolbar.value} | {html_escape(hint)}")
