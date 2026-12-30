from __future__ import annotations

from abc import ABC, abstractmethod
from argparse import ArgumentParser, Namespace, RawDescriptionHelpFormatter
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel

from consortium.client.models.context_models import ConnectedContext
from consortium.client.models.interpreter_signal_models import (
    ContinueSignal,
    InterpreterSignal,
)
from consortium.client.models.template_models import TemplateInUse
from consortium.client.repl_interface.argparse_actions import ExtendedHelpAction
from consortium.client.repl_interface.autocompletes import Autocomplete
from consortium.client.repl_interface.base_command import BaseConnectedCommand
from consortium.client.ui.formatters import (
    format_argparse_epilog,
    format_value_type_specification_epilog,
    format_value_type_specification_with_examples_epilog,
)
from consortium.client.ui.messages import print_error, print_info, print_success
from consortium.client.ui.options.browser import browse_options
from consortium.client.ui.options.changes import (
    edit_value,
    modified_option_names,
    reset_value,
    reset_values,
    set_value,
    undo_change,
    unset_value,
)
from consortium.client.ui.options.feedback import print_unknown_option
from consortium.client.ui.options.formatting import pluralize
from consortium.client.ui.options.rendering import (
    print_option_info,
    print_option_list,
    print_raw_option_info,
)
from consortium.client.ui.prompts import can_prompt, confirm_yes_no
from consortium.client.utils.commands.arguments import (
    add_full_id_argument,
    add_limit_argument,
    add_search_argument,
    add_sort_arguments,
    get_sort_value,
)
from consortium.client.utils.commands.options import (
    convert_option_value_strings_to_option_value,
)
from consortium.client.utils.commands.resource_ids import resolve_id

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
    # The `Literal` of the values the list can be sorted by.
    template_sort_type: Any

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
        add_search_argument(
            parser=parser_list, searched_fields="label, name or description"
        )
        add_sort_arguments(parser=parser_list, sort_type=self.template_sort_type)
        add_limit_argument(parser=parser_list)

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

    async def _resolve_template_id(
        self,
        parsed_args: Namespace,
        context: TContext,
    ) -> str | None:
        return await resolve_id(
            typed_id=getattr(parsed_args, self.template_id_arg),
            list_method=self._get_list_method(context.client_session.rest_api),
            id_field=self.template_id_arg,
            kind=self.template_kind,
        )

    @abstractmethod
    def _get_list_method(
        self, rest_api: RestAPI
    ) -> Callable[..., Awaitable[list[Any]]]: ...

    @abstractmethod
    def _display_all_templates(self, templates: list[Any], full_id: bool) -> None: ...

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
        templates = await self._get_list_method(context.client_session.rest_api)(
            search=parsed_args.search,
            sort=get_sort_value(
                parsed_args=parsed_args, sort_type=self.template_sort_type
            ),
            limit=parsed_args.limit,
        )
        self._display_all_templates(templates=templates, full_id=parsed_args.full_id)
        return ContinueSignal()

    async def _handle_info_sub_command(
        self,
        parsed_args: Namespace,
        context: TContext,
    ) -> InterpreterSignal:
        template_id = await self._resolve_template_id(
            parsed_args=parsed_args,
            context=context,
        )
        if template_id is None:
            return ContinueSignal()

        await self._display_template_info(
            rest_api=context.client_session.rest_api,
            template_id=template_id,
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
    def _get_list_method(
        self, rest_api: RestAPI
    ) -> Callable[..., Awaitable[list[Any]]]: ...

    @abstractmethod
    async def _get_template_by_id(
        self,
        rest_api: RestAPI,
        template_id: str,
    ) -> BaseModel: ...

    @abstractmethod
    def _build_switch_signal(self, template: Any) -> InterpreterSignal: ...

    async def run(self, context: TContext) -> InterpreterSignal:
        template_id = await resolve_id(
            typed_id=getattr(context.parsed_args, self.template_id_arg)[0],
            list_method=self._get_list_method(context.client_session.rest_api),
            id_field=self.template_id_arg,
            kind=self.template_kind,
        )
        if template_id is None:
            return ContinueSignal()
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
        parser_list = subparsers.add_parser(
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
                  option list --missing
                  option list --modified --verbose
                  option list --filter port
                """,
            ),
        )
        parser_list.add_argument(
            "--modified",
            help=(
                "Only list options whose value is not the default. With --missing, "
                "list the options that are either one."
            ),
            action="store_true",
            default=False,
        )
        parser_list.add_argument(
            "--missing",
            help="Only list required options that have no value.",
            action="store_true",
            default=False,
        )
        parser_list.add_argument(
            "--filter",
            help="Only list options with this text in their name or description.",
            metavar="TEXT",
            default=None,
        )
        parser_list.add_argument(
            "--verbose",
            help="Show the description of each option.",
            action="store_true",
            default=False,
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
        parser_info.add_argument(
            "--raw",
            help="Show the option exactly as the server described it.",
            action="store_true",
            default=False,
        )

    @abstractmethod
    def _get_template(self, context: TContext) -> TemplateInUse: ...

    def _handle_list_sub_command(
        self,
        parsed_args: Namespace,
        context: TContext,
    ) -> InterpreterSignal:
        print_option_list(
            template=self._get_template(context),
            title=f"{self.template_title} Options",
            only_modified=parsed_args.modified,
            only_missing=parsed_args.missing,
            search=parsed_args.filter,
            verbose=parsed_args.verbose,
        )

        return ContinueSignal()

    def _handle_info_sub_command(
        self,
        parsed_args: Namespace,
        context: TContext,
    ) -> InterpreterSignal:
        template = self._get_template(context)
        option_name = parsed_args.option_name[0]

        if option_name not in template.options:
            print_unknown_option(
                template_kind=self.template_kind,
                option_name=option_name,
                option_names=template.options,
            )
            return ContinueSignal()

        if parsed_args.raw:
            print_raw_option_info(
                template=template,
                option_name=option_name,
                title=self.template_title,
            )
        else:
            print_option_info(
                template=template,
                option_name=option_name,
                title=self.template_title,
            )

        return ContinueSignal()

    async def run(self, context: TContext) -> InterpreterSignal:
        parsed_args = context.parsed_args

        match parsed_args.sub_command:
            case "list":
                return self._handle_list_sub_command(
                    parsed_args=parsed_args,
                    context=context,
                )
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
    autocompletes = Autocomplete.TEMPLATE_OPTION_WITH_VALUES
    template_kind: str
    template_article: str

    def configure_parser(self, parser: ArgumentParser) -> None:
        parser.add_argument(
            "option_name",
            help=(
                f"Name of the {self.template_kind} option to set the value of. "
                "Leave it out to browse all of the options."
            ),
            nargs="?",
            default=None,
        )
        parser.add_argument(
            "option_values",
            help=(
                f"Value to set {self.template_kind} option to. Leave it out to edit "
                "the value interactively."
            ),
            nargs="*",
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

        option_name = parsed_args.option_name
        option_values = parsed_args.option_values
        value_type = parsed_args.value_type
        interactive = can_prompt(
            from_resource_file=context.repl_state.run_from_resource_file
        )

        if value_type is not None and not option_values:
            print_error(
                "--value-type needs a value: set <option> <value> --value-type "
                f"{value_type}"
            )
            return ContinueSignal()

        if option_name is None:
            if not template.options:
                print_info(f"This {self.template_kind} has no options.")
            elif interactive:
                await browse_options(template=template)
            else:
                print_error(
                    "Browsing the options needs an interactive terminal. Use "
                    "'option list' to review them and 'set <option> <value>' to "
                    "set one."
                )
            return ContinueSignal()

        try:
            option = template.options[option_name]
        except KeyError:
            print_unknown_option(
                template_kind=self.template_kind,
                option_name=option_name,
                option_names=template.options,
            )
            return ContinueSignal()

        if not option_values:
            if interactive:
                await edit_value(template=template, option_name=option_name)
            else:
                print_error(
                    f"Editing '{option_name}' needs an interactive terminal. Give "
                    f"it a value: set {option_name} <value>"
                )
            return ContinueSignal()

        try:
            option_name, option_value = convert_option_value_strings_to_option_value(
                option=option,
                value_strings=option_values,
                value_type_flag=value_type,
            )
        except ValueError as exc:
            print_error(exc)
            return ContinueSignal()
        set_value(template=template, option_name=option_name, value=option_value)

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

        if option_name not in template.options:
            print_unknown_option(
                template_kind=self.template_kind,
                option_name=option_name,
                option_names=template.options,
            )
            return ContinueSignal()

        unset_value(template=template, option_name=option_name)

        return ContinueSignal()


class BaseTemplateResetOptionCommand[TContext: ConnectedContext = ConnectedContext](
    BaseConnectedCommand[TContext], ABC
):
    name = "reset"
    epilog = format_argparse_epilog(
        """
        Examples:
          reset option_name
          reset --all
        """,
    )
    autocompletes = Autocomplete.TEMPLATE_OPTION
    template_kind: str

    def configure_parser(self, parser: ArgumentParser) -> None:
        target = parser.add_mutually_exclusive_group(required=True)
        target.add_argument(
            "option_name",
            help=f"Name of the {self.template_kind} option to reset.",
            nargs="?",
            default=None,
        )
        target.add_argument(
            "--all",
            help=(
                "Reset every option. Asks for confirmation, except in a resource file."
            ),
            action="store_true",
            default=False,
        )

    @abstractmethod
    def _get_template(self, context: TContext) -> TemplateInUse: ...

    async def _reset_all(self, context: TContext) -> None:
        template = self._get_template(context)
        option_names = modified_option_names(template)
        if not option_names:
            print_info("Every option already has its default value")
            return
        options = pluralize(len(option_names), "option", "options")
        # With nobody to ask, the command itself is the decision, and `undo` reverts it.
        if can_prompt(
            from_resource_file=context.repl_state.run_from_resource_file
        ) and not await confirm_yes_no(
            f"Reset {options} to the default value? [y/N]: "
        ):
            return
        reset_values(template=template, option_names=option_names)

    async def run(self, context: TContext) -> InterpreterSignal:
        if context.parsed_args.all:
            await self._reset_all(context)
            return ContinueSignal()

        template = self._get_template(context)
        option_name = context.parsed_args.option_name

        if option_name not in template.options:
            print_unknown_option(
                template_kind=self.template_kind,
                option_name=option_name,
                option_names=template.options,
            )
            return ContinueSignal()

        reset_value(template=template, option_name=option_name)

        return ContinueSignal()


class BaseTemplateUndoOptionCommand[TContext: ConnectedContext = ConnectedContext](
    BaseConnectedCommand[TContext], ABC
):
    name = "undo"
    epilog = format_argparse_epilog(
        """
        Examples:
          undo

        Notes:
          Run it again to undo the change before that.
        """,
    )

    @abstractmethod
    def _get_template(self, context: TContext) -> TemplateInUse: ...

    async def run(self, context: TContext) -> InterpreterSignal:
        undo_change(template=self._get_template(context))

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
