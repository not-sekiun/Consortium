from __future__ import annotations

from abc import ABC, abstractmethod
from argparse import ArgumentParser
from typing import TYPE_CHECKING, Any

from consortium.api.models.option_models import OptionModel
from consortium.client.models.context_models import ConnectedContext
from consortium.client.models.interpreter_signal_models import (
    ContinueSignal,
    InterpreterSignal,
)
from consortium.client.repl_interface.argparse_actions import ExtendedHelpAction
from consortium.client.repl_interface.base_command import BaseConnectedCommand
from consortium.client.ui.formatters import (
    format_value_type_specification_epilog,
    format_value_type_specification_with_examples_epilog,
)
from consortium.client.ui.messages import print_error, print_success
from consortium.client.utils.commands.options import (
    convert_option_value_strings_to_option_value,
)

if TYPE_CHECKING:
    from consortium.api.rest import RestAPI


class BaseParameterUpdateCommand(BaseConnectedCommand, ABC):
    name = "update"
    epilog = format_value_type_specification_epilog()
    resource_kind: str
    resource_article: str
    resource_id_arg: str

    def configure_parser(self, parser: ArgumentParser) -> None:
        parser.add_argument(
            self.resource_id_arg,
            help=f"ID of the {self.resource_kind} to update the parameters of.",
            nargs=1,
        )
        parser.add_argument(
            "parameter_name",
            help=f"Name of the {self.resource_kind} parameter to set the value of.",
            nargs=1,
        )
        parser.add_argument(
            "parameter_values",
            help=f"Value to set {self.resource_kind} parameter to.",
            nargs="+",
        )
        parser.add_argument(
            "--value-type",
            "-t",
            help=(
                f"Value type to use for {self.resource_article} {self.resource_kind} "
                "parameter. Applies to all values."
            ),
            choices={"str", "int", "float", "bool"},
            nargs="?",
            default=None,
            metavar="VALUE_TYPE",
        )
        parser.add_argument(
            "--help-full",
            help=(
                "Show this help message and include detailed examples "
                "for specifying option value types."
            ),
            action=ExtendedHelpAction,
            epilog=format_value_type_specification_with_examples_epilog(
                example_prefix=f"update <{self.resource_id_arg}> <parameter_name>",
            ),
        )

    @abstractmethod
    async def _resolve_resource_id(
        self,
        rest_api: RestAPI,
        typed_id: str,
    ) -> str | None: ...

    @abstractmethod
    async def _get_template_options(
        self,
        rest_api: RestAPI,
        resource_id: str,
    ) -> dict[str, OptionModel]: ...

    @abstractmethod
    async def _update_resource_parameter(
        self,
        rest_api: RestAPI,
        resource_id: str,
        parameter_name: str,
        parameter_value: Any,
    ) -> None: ...

    async def run(self, context: ConnectedContext) -> InterpreterSignal:
        parsed_args = context.parsed_args
        rest_api = context.client_session.rest_api
        resource_id = await self._resolve_resource_id(
            rest_api=rest_api,
            typed_id=getattr(parsed_args, self.resource_id_arg)[0],
        )
        if resource_id is None:
            return ContinueSignal()

        template_options = await self._get_template_options(
            rest_api=rest_api,
            resource_id=resource_id,
        )

        parameter_name = parsed_args.parameter_name[0]
        try:
            option = template_options[parameter_name]
        except KeyError:
            print_error(
                f"{self.resource_kind.capitalize()} parameter not found: "
                f"'{parameter_name}'",
            )
            return ContinueSignal()

        try:
            parameter_name, parameter_value = (
                convert_option_value_strings_to_option_value(
                    option=option,
                    value_strings=parsed_args.parameter_values,
                    value_type_flag=parsed_args.value_type,
                )
            )
            await self._update_resource_parameter(
                rest_api=rest_api,
                resource_id=resource_id,
                parameter_name=parameter_name,
                parameter_value=parameter_value,
            )
            print_success(
                f"Updated {self.resource_kind} parameter '{parameter_name}' "
                f"to '{parameter_value}'",
            )
        except ValueError as exc:
            print_error(exc)
            return ContinueSignal()

        return ContinueSignal()
