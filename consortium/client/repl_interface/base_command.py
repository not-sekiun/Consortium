from __future__ import annotations

from abc import ABC, abstractmethod
from argparse import ArgumentParser, Namespace, RawDescriptionHelpFormatter
from typing import TYPE_CHECKING, Self

from consortium.client.models.context_models import (
    AnyContext,
    ConnectedContext,
    DisconnectedContext,
)
from consortium.client.models.interpreter_signal_models import InterpreterSignal
from consortium.client.repl_interface.autocompletes import (
    AutocompleteSpec,
    normalize_autocompletes,
)

if TYPE_CHECKING:
    from consortium.client.repl_interface.command_registry import CommandRegistry


class BaseCommand[TContext: AnyContext = AnyContext](ABC):
    name: str
    description: str = ""
    epilog: str = ""
    group: str = ""
    # Declared in the shorthand form described in `AutocompleteSpec` and normalized to
    # a nested dictionary by `__init_subclass__`
    autocompletes: AutocompleteSpec = None

    def __init__(self):
        self.parser = ArgumentParser(
            prog=self.name,
            description=self.description,
            formatter_class=RawDescriptionHelpFormatter,
            epilog=self.epilog,
            suggest_on_error=True,
        )
        self.configure_parser(self.parser)

    def __init_subclass__(cls, **kwargs):
        super().__init_subclass__(**kwargs)
        # Normalize autocompletes to the standard nested dictionary format terminated
        # by `None` expected by autocompletion dictionaries. Any runtime sentinels in
        # there stay untouched until an interpreter resolves them.
        cls.autocompletes = normalize_autocompletes(cls.autocompletes)

    @classmethod
    def from_registry(cls, command_registry: CommandRegistry) -> Self:
        return cls()

    @property
    def summary(self) -> str:
        return f"description: {self.description}\n{self.parser.format_usage()}"

    def configure_parser(self, parser: ArgumentParser) -> None:
        return None

    def parse_arguments(self, arguments: list[str]) -> Namespace:
        return self.parser.parse_args(arguments)

    @abstractmethod
    async def run(self, context: TContext) -> InterpreterSignal: ...


class BaseConnectedCommand[TContext: ConnectedContext = ConnectedContext](
    BaseCommand[TContext], ABC
):
    @abstractmethod
    async def run(self, context: TContext) -> InterpreterSignal: ...


class BaseDisconnectedCommand(BaseCommand[DisconnectedContext], ABC):
    @abstractmethod
    async def run(self, context: DisconnectedContext) -> InterpreterSignal: ...
