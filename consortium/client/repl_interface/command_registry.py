from argparse import Namespace
from collections.abc import Callable, Iterable

from consortium.client.models.alias_models import Alias
from consortium.client.models.command_info_model import CommandInfo
from consortium.client.models.context_models import AnyContext
from consortium.client.models.interpreter_signal_models import (
    ContinueSignal,
    InterpreterSignal,
)
from consortium.client.repl_interface.alias_expander import expand_aliases
from consortium.client.repl_interface.autocompletes import (
    Autocomplete,
    AutocompleteResolutions,
    iter_autocompletes,
    resolve_autocompletes,
)
from consortium.client.repl_interface.base_command import BaseCommand
from consortium.client.repl_interface.custom_completer import CompletionsDict
from consortium.client.repl_interface.lexer import tokenize
from consortium.client.repl_interface.parser import ParsedCommand, parse
from consortium.client.utils.printer_utils import print_error

type ContextFactory = Callable[[ParsedCommand, Namespace], AnyContext]
type CommandSpec = BaseCommand | type[BaseCommand]


class CommandRegistry:
    def __init__(self, commands: Iterable[CommandSpec] = ()):
        self._commands: dict[str, BaseCommand] = {}
        self._commands_info: dict[str, CommandInfo] = {}
        for command in commands:
            self.register(command)

    @property
    def commands(self) -> dict[str, BaseCommand]:
        return self._commands

    @property
    def commands_info(self) -> dict[str, CommandInfo]:
        return self._commands_info

    def register(self, command: CommandSpec) -> None:
        if isinstance(command, type):
            if not issubclass(command, BaseCommand):
                raise TypeError(
                    f"Expected BaseCommand instance or subclass, got {command!r}"
                )
            command = command()
        elif not isinstance(command, BaseCommand):
            raise TypeError(
                f"Expected BaseCommand instance or subclass, got {type(command).__name__}"
            )
        self._commands[command.name] = command
        self._commands_info[command.name] = CommandInfo(
            name=command.name,
            description=command.description,
            group=command.group,
            summary=command.summary,
        )

    def unregister(self, name: str) -> None:
        del self._commands[name]
        del self._commands_info[name]

    def get_autocompletes(self) -> tuple[Autocomplete, ...]:
        return tuple(
            dict.fromkeys(
                sentinel
                for command in self._commands.values()
                for sentinel in iter_autocompletes(command.autocompletes)
            )
        )

    def build_completions_dict(
        self, resolutions: AutocompleteResolutions | None = None
    ) -> CompletionsDict:
        resolutions = {Autocomplete.COMMANDS: list(self._commands)} | dict(
            resolutions or {}
        )
        return {
            name: resolve_autocompletes(
                autocompletes=command.autocompletes,
                resolutions=resolutions,
            )
            for name, command in self._commands.items()
        }

    @staticmethod
    def parse_input_string(
        input_string: str, aliases: dict[str, Alias] | None = None
    ) -> ParsedCommand:
        tokenized_string = tokenize(input_string=input_string)
        if aliases:
            tokenized_string.tokens = expand_aliases(
                tokens=tokenized_string.tokens, aliases=aliases
            )
        return parse(tokenized_string=tokenized_string)

    async def dispatch(
        self, parsed_command: ParsedCommand, context_factory: ContextFactory
    ) -> InterpreterSignal:
        command = self._commands.get(parsed_command.command)
        if command is None:
            print_error(f"Command '{parsed_command.command}' not found")
            return ContinueSignal()

        try:
            parsed_args = command.parse_arguments(parsed_command.arguments)
        except SystemExit:
            # argparse exits on --help or invalid input; execution exits propagate.
            return ContinueSignal()

        return await command.run(context=context_factory(parsed_command, parsed_args))
