from __future__ import annotations

import copy
from abc import ABC, abstractmethod
from argparse import ArgumentParser, Namespace, RawDescriptionHelpFormatter
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel
from rich.table import Table
from rich.text import Text

from consortium.api.models.option_models import (
    ChoiceValueOptionModel,
    DictionaryValueOptionModel,
    ListValueOptionModel,
    SingleValueOptionModel,
    ToggleableChoicesValueOptionModel,
)
from consortium.client.models.context_models import ConnectedContext
from consortium.client.models.interpreter_signal_models import (
    ContinueSignal,
    InterpreterSignal,
)
from consortium.client.models.template_models import TemplateInUse
from consortium.client.repl_interface.argparse_actions import ExtendedHelpAction
from consortium.client.repl_interface.autocompletes import Autocomplete
from consortium.client.repl_interface.base_command import BaseConnectedCommand
from consortium.client.ui.console import console
from consortium.client.ui.formatters import (
    format_argparse_epilog,
    format_snake_case_to_title,
    format_value_type_specification_epilog,
    format_value_type_specification_with_examples_epilog,
)
from consortium.client.ui.messages import print_error, print_info, print_success
from consortium.client.ui.tables import add_table_row
from consortium.client.utils.commands.arguments import add_full_id_argument
from consortium.client.utils.commands.options import (
    convert_option_value_strings_to_option_value,
)

if TYPE_CHECKING:
    from consortium.api.rest import RestAPI


class BaseTemplateCommand[TContext: ConnectedContext = ConnectedContext](
    BaseConnectedCommand[TContext], ABC
):
    name = "template"
    epilog = format_argparse_epilog(
        """
        Examples:
          template list
          template info 123e4567-e89b-12d3-a456-426614174000

        Notes:
          Every sub-command carries its own help, for example:
            template info --help
        """,
    )
    _SCOPED_EPILOG = format_argparse_epilog(
        """
        Examples:
          template list
          template info
          template info 123e4567-e89b-12d3-a456-426614174000

        Notes:
          Every sub-command carries its own help, for example:
            template info --help
        """,
    )
    template_kind: str
    template_article: str
    template_id_arg: str
    template_id_nargs: str | None = None
    use_current_template: bool = False

    def configure_parser(self, parser: ArgumentParser) -> None:
        subparsers = parser.add_subparsers(
            help="Available sub-commands", dest="sub_command", required=True
        )

        # list sub-command
        parser_list = subparsers.add_parser(
            "list",
            help=f"List all {self.template_kind}s along with their essential information.",
            formatter_class=RawDescriptionHelpFormatter,
            epilog=format_argparse_epilog(
                """
                Examples:
                  template list
                """,
            ),
        )
        add_full_id_argument(parser=parser_list)

        # info sub-command
        if self.use_current_template:
            info_help = (
                f"Display information about the current {self.template_kind}, or about "
                f"a specific {self.template_kind} by its ID."
            )
            info_template_id_help = (
                f"ID of the {self.template_kind} to display information for (defaults "
                f"to the current {self.template_kind} if not provided)."
            )
            info_epilog = format_argparse_epilog(
                f"""
                Examples:
                  template info  # Displays detailed information for the currently selected {self.template_kind} being used if the {self.template_kind} ID is not specified.
                  template info 123e4567-e89b-12d3-a456-426614174000
                """,
            )
        else:
            info_help = (
                f"Display information about {self.template_article} "
                f"{self.template_kind} by its ID."
            )
            info_template_id_help = (
                f"ID of the {self.template_kind} to display information for."
            )
            info_epilog = format_argparse_epilog(
                """
                Examples:
                  template info 123e4567-e89b-12d3-a456-426614174000
                """,
            )

        parser_info = subparsers.add_parser(
            "info",
            help=info_help,
            formatter_class=RawDescriptionHelpFormatter,
            epilog=info_epilog,
        )
        parser_info.add_argument(
            self.template_id_arg,
            help=info_template_id_help,
            nargs=self.template_id_nargs,
            default=None,
        )

    def _resolve_template_id(
        self,
        parsed_args: Namespace,
        context: TContext,
    ) -> str:
        return getattr(parsed_args, self.template_id_arg)

    @abstractmethod
    async def _display_all_templates(
        self, rest_api: RestAPI, full_id: bool
    ) -> None: ...

    @abstractmethod
    async def _display_template_info(
        self,
        rest_api: RestAPI,
        template_id: str,
    ) -> None: ...

    async def _handle_list_sub_command(
        self,
        parsed_args: Namespace,
        context: TContext,
    ) -> InterpreterSignal:
        await self._display_all_templates(
            rest_api=context.client_session.rest_api, full_id=parsed_args.full_id
        )
        return ContinueSignal()

    async def _handle_info_sub_command(
        self,
        parsed_args: Namespace,
        context: TContext,
    ) -> InterpreterSignal:
        await self._display_template_info(
            rest_api=context.client_session.rest_api,
            template_id=self._resolve_template_id(
                parsed_args=parsed_args,
                context=context,
            ),
        )
        return ContinueSignal()

    async def run(self, context: TContext) -> InterpreterSignal:
        parsed_args = context.parsed_args

        match parsed_args.sub_command:
            case "list":
                return await self._handle_list_sub_command(
                    parsed_args=parsed_args,
                    context=context,
                )
            case "info":
                return await self._handle_info_sub_command(
                    parsed_args=parsed_args,
                    context=context,
                )
            case _:
                raise AssertionError(
                    f"Unknown template sub-command '{parsed_args.sub_command}'",
                )


class BaseTemplateUseCommand[TContext: ConnectedContext = ConnectedContext](
    BaseConnectedCommand[TContext], ABC
):
    name = "use"
    epilog = format_argparse_epilog(
        """
        Examples:
          use 123e4567-e89b-12d3-a456-426614174000
        """,
    )
    template_kind: str
    template_id_arg: str

    def configure_parser(self, parser: ArgumentParser) -> None:
        parser.add_argument(
            self.template_id_arg,
            help=f"ID of the {self.template_kind} to use.",
            nargs=1,
        )

    def _get_current_template(self, context: TContext) -> TemplateInUse | None:
        return None

    @abstractmethod
    async def _get_template_by_id(
        self,
        rest_api: RestAPI,
        template_id: str,
    ) -> BaseModel: ...

    @abstractmethod
    def _build_switch_signal(self, template: Any) -> InterpreterSignal: ...

    async def run(self, context: TContext) -> InterpreterSignal:
        template_id = getattr(context.parsed_args, self.template_id_arg)[0]
        current_template = self._get_current_template(context)

        if current_template is not None and template_id == str(
            current_template.template_id
        ):
            print_error(
                f"Already using {self.template_kind}: '{current_template.name}' "
                f"({current_template.template_id})",
            )
            return ContinueSignal()

        template = await self._get_template_by_id(
            rest_api=context.client_session.rest_api,
            template_id=template_id,
        )
        print_info(
            f"Using {self.template_kind}: '{template.name}' "
            f"({getattr(template, self.template_id_arg)})",
        )
        return self._build_switch_signal(template=template)


class BaseTemplateOptionCommand[TContext: ConnectedContext = ConnectedContext](
    BaseConnectedCommand[TContext], ABC
):
    name = "option"
    autocompletes = {
        "list": None,
        "info": Autocomplete.TEMPLATE_OPTION,
    }
    template_kind: str
    template_title: str
    example_option_name: str

    def configure_parser(self, parser: ArgumentParser) -> None:
        subparsers = parser.add_subparsers(
            help="Available sub-commands", dest="sub_command", required=True
        )

        # list sub-command
        subparsers.add_parser(
            "list",
            help=(
                f"List all options for the current {self.template_kind} along with "
                "their essential information."
            ),
            formatter_class=RawDescriptionHelpFormatter,
            epilog=format_argparse_epilog(
                """
                Examples:
                  option list
                """,
            ),
        )

        # info sub-command
        parser_info = subparsers.add_parser(
            "info",
            help=(
                f"Display information about a specific {self.template_kind} option "
                "by its name."
            ),
            formatter_class=RawDescriptionHelpFormatter,
            epilog=format_argparse_epilog(
                f"""
                Examples:
                  option info {self.example_option_name}
                """,
            ),
        )
        parser_info.add_argument(
            "option_name",
            help=f"Name of the {self.template_kind} option to display information for.",
            nargs=1,
        )

    @abstractmethod
    def _get_template(self, context: TContext) -> TemplateInUse: ...

    def _handle_list_sub_command(self, context: TContext) -> InterpreterSignal:
        template = self._get_template(context)

        table = Table(title=f"{self.template_title} Options", highlight=True)
        table.add_column("Name")
        table.add_column("Option Type")
        table.add_column("Description")
        table.add_column("Required")
        table.add_column("Current Value")
        for option_name, option in sorted(template.options.items()):
            value = template.option_values[option_name]
            add_table_row(
                table,
                option_name,
                option.option_type,
                option.description,
                str(option.required),
                str(value) if value is not None else "",
            )
        console.print(table, "")

        return ContinueSignal()

    def _handle_info_sub_command(
        self,
        parsed_args: Namespace,
        context: TContext,
    ) -> InterpreterSignal:
        template = self._get_template(context)
        option_name = parsed_args.option_name[0]

        try:
            option = template.options[option_name]
        except KeyError:
            print_error(
                f"{self.template_kind.capitalize()} option not found: '{option_name}'",
            )
            return ContinueSignal()

        table = Table(
            title=f"{self.template_title} Option Information",
            highlight=True,
            show_footer=True,
        )
        table.add_column("Information", footer="[bold yellow]Current Value[/]")
        value = template.option_values[option_name]
        table.add_column(
            "Data",
            footer=Text(str(value)) if value is not None else "",
        )
        for key, field_value in option.model_dump(mode="json").items():
            add_table_row(table, format_snake_case_to_title(key), str(field_value))
        console.print(table, "")

        return ContinueSignal()

    async def run(self, context: TContext) -> InterpreterSignal:
        parsed_args = context.parsed_args

        match parsed_args.sub_command:
            case "list":
                return self._handle_list_sub_command(context=context)
            case "info":
                return self._handle_info_sub_command(
                    parsed_args=parsed_args,
                    context=context,
                )
            case _:
                raise AssertionError(
                    f"Unknown option sub-command '{parsed_args.sub_command}'",
                )


class BaseTemplateSetOptionCommand[TContext: ConnectedContext = ConnectedContext](
    BaseConnectedCommand[TContext], ABC
):
    name = "set"
    epilog = format_value_type_specification_epilog()
    autocompletes = Autocomplete.TEMPLATE_OPTION
    template_kind: str
    template_article: str

    def configure_parser(self, parser: ArgumentParser) -> None:
        parser.add_argument(
            "option_name",
            help=f"Name of the {self.template_kind} option to set the value of.",
            nargs=1,
        )
        parser.add_argument(
            "option_values",
            help=f"Value to set {self.template_kind} option to.",
            nargs="+",
        )
        parser.add_argument(
            "--value-type",
            "-t",
            help=(
                f"Value type to use for {self.template_article} {self.template_kind} "
                "option. Applies to all values."
            ),
            choices={"str", "int", "float", "bool"},
            nargs="?",
            default=None,
            metavar="VALUE_TYPE",
        )
        parser.add_argument(
            "--help-full",
            help="Show full help message with examples.",
            action=ExtendedHelpAction,
            epilog=format_value_type_specification_with_examples_epilog(
                example_prefix="set <option_name>",
            ),
        )

    @abstractmethod
    def _get_template(self, context: TContext) -> TemplateInUse: ...

    async def run(self, context: TContext) -> InterpreterSignal:
        parsed_args = context.parsed_args
        template = self._get_template(context)

        option_name = parsed_args.option_name[0]
        option_values = parsed_args.option_values
        value_type = parsed_args.value_type

        try:
            option = template.options[option_name]
        except KeyError:
            print_error(
                f"{self.template_kind.capitalize()} option not found: '{option_name}'",
            )
            return ContinueSignal()

        try:
            option_name, option_value = convert_option_value_strings_to_option_value(
                option=option,
                value_strings=option_values,
                value_type_flag=value_type,
            )
            template.option_values[option_name] = option_value
            print_success(
                f"Set {self.template_kind} option '{option_name}' to '{option_value}'",
            )
        except ValueError as exc:
            print_error(exc)
            return ContinueSignal()

        return ContinueSignal()


class BaseTemplateUnsetOptionCommand[TContext: ConnectedContext = ConnectedContext](
    BaseConnectedCommand[TContext], ABC
):
    name = "unset"
    epilog = format_argparse_epilog(
        """
        Examples:
          unset option_name
        """,
    )
    autocompletes = Autocomplete.TEMPLATE_OPTION
    template_kind: str

    def configure_parser(self, parser: ArgumentParser) -> None:
        parser.add_argument(
            "option_name",
            help=f"Name of the {self.template_kind} option to unset the value of.",
            nargs=1,
        )

    @abstractmethod
    def _get_template(self, context: TContext) -> TemplateInUse: ...

    async def run(self, context: TContext) -> InterpreterSignal:
        template = self._get_template(context)
        option_name = context.parsed_args.option_name[0]

        try:
            option = template.options[option_name]
        except KeyError:
            print_error(
                f"{self.template_kind.capitalize()} option not found: '{option_name}'",
            )
            return ContinueSignal()

        if isinstance(option, ListValueOptionModel):
            template.option_values[option_name] = []
            print_success(
                f"Unset {self.template_kind} option: '{option_name}'",
            )
        elif isinstance(option, DictionaryValueOptionModel):
            template.option_values[option_name] = {}
            print_success(
                f"Unset {self.template_kind} option: '{option_name}'",
            )
        elif isinstance(option, ToggleableChoicesValueOptionModel):
            print_error(
                f"{self.template_kind.capitalize()} option '{option_name}' is of "
                f"option type '{option.option_type}' which cannot be unset",
            )
        elif isinstance(option, SingleValueOptionModel | ChoiceValueOptionModel):
            template.option_values[option_name] = None
            print_success(
                f"Unset {self.template_kind} option: '{option_name}'",
            )
        else:
            raise AssertionError(
                f"Unhandled option type '{option.option_type}' "
                f"for {self.template_kind} option unset",
            )

        return ContinueSignal()


class BaseTemplateResetOptionCommand[TContext: ConnectedContext = ConnectedContext](
    BaseConnectedCommand[TContext], ABC
):
    name = "reset"
    epilog = format_argparse_epilog(
        """
        Examples:
          reset option_name
        """,
    )
    autocompletes = Autocomplete.TEMPLATE_OPTION
    template_kind: str

    def configure_parser(self, parser: ArgumentParser) -> None:
        parser.add_argument(
            "option_name",
            help=f"Name of the {self.template_kind} option to reset.",
            nargs=1,
        )

    @abstractmethod
    def _get_template(self, context: TContext) -> TemplateInUse: ...

    async def run(self, context: TContext) -> InterpreterSignal:
        template = self._get_template(context)
        option_name = context.parsed_args.option_name[0]

        try:
            option = template.options[option_name]
        except KeyError:
            print_error(
                f"{self.template_kind.capitalize()} option not found: '{option_name}'",
            )
            return ContinueSignal()

        value = copy.deepcopy(option.default_value)
        template.option_values[option_name] = value
        print_success(
            f"Reset {self.template_kind} option '{option_name}' to its default "
            f"value '{value}'",
        )

        return ContinueSignal()


class BaseTemplateCreateCommand[TContext: ConnectedContext = ConnectedContext](
    BaseConnectedCommand[TContext], ABC
):
    name = "create"
    template_id_key: str
    resource_kind: str
    resource_id_key: str

    def configure_parser(self, parser: ArgumentParser) -> None:
        parser.add_argument(
            "-n",
            "--name",
            help=(
                f"Name to give the created {self.resource_kind} (defaults to a "
                "randomly generated one)."
            ),
            nargs="?",
        )
        parser.add_argument(
            "-d",
            "--description",
            help=f"Description to give the created {self.resource_kind}.",
            nargs="?",
            default="",
        )
        parser.add_argument(
            "--no-start",
            help=f"Create the {self.resource_kind} without starting it.",
            action="store_true",
            default=False,
        )

    @abstractmethod
    def _get_template(self, context: TContext) -> TemplateInUse: ...

    @abstractmethod
    async def _create_resource(
        self,
        rest_api: RestAPI,
        template_id: str,
        option_values: dict[str, Any],
        name: str | None,
        description: str,
    ) -> BaseModel: ...

    @abstractmethod
    async def _start_resource(
        self,
        rest_api: RestAPI,
        resource_id: str,
    ) -> None: ...

    async def run(self, context: TContext) -> InterpreterSignal:
        parsed_args = context.parsed_args
        rest_api = context.client_session.rest_api
        template = self._get_template(context)
        template_id = str(template.template_id)
        option_values = dict(template.option_values)

        # Display metadata is sent outside `options` so templates declaring their own
        # `name` or `description` option keep setting them via `set`.
        resource = await self._create_resource(
            rest_api=rest_api,
            template_id=template_id,
            option_values=option_values,
            name=parsed_args.name,
            description=parsed_args.description,
        )
        resource_id = getattr(resource, self.resource_id_key)
        resource_name = resource.name
        # Before the start, which can fail and leave it created.
        print_success(
            f"Created {self.resource_kind}: '{resource_name}' ({resource_id})",
        )
        if not parsed_args.no_start:
            await self._start_resource(
                rest_api=rest_api,
                resource_id=resource_id,
            )
            print_success(
                f"Started {self.resource_kind}: '{resource_name}' ({resource_id})",
            )

        return ContinueSignal()
