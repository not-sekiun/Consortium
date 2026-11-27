import copy
from argparse import ArgumentParser

from consortium.client.models.context_models import UseListenerTemplateContext
from consortium.client.models.interpreter_signal_models import (
    ContinueSignal,
    InterpreterSignal,
)
from consortium.client.repl_interface.autocompletes import Autocomplete
from consortium.client.repl_interface.base_command import (
    BaseConnectedCommand,
)
from consortium.client.utils.formatter_utils import format_argparse_epilog
from consortium.client.utils.printer_utils import print_error, print_success


class ListenerTemplateResetOptionCommand(
    BaseConnectedCommand[UseListenerTemplateContext]
):
    name = "reset"
    description = "Reset the current listener template's option to its default value"
    epilog = format_argparse_epilog(
        """
        Examples:
          reset option_name
        """,
    )
    group = "Listener Template Management Commands"
    autocompletes = Autocomplete.TEMPLATE_OPTION

    def configure_parser(self, parser: ArgumentParser) -> None:
        parser.add_argument(
            "option_name",
            help="Name of the listener template option to reset.",
            nargs=1,
        )

    async def run(self, context: UseListenerTemplateContext) -> InterpreterSignal:
        parsed_args = context.parsed_args
        listener_template_options = context.listener_template["options"]
        option_name = parsed_args.option_name[0]

        try:
            option = listener_template_options[option_name]
        except KeyError:
            print_error(
                f"Listener template option not found: '{option_name}'",
            )
            return ContinueSignal()

        option["value"] = copy.deepcopy(option["default_value"])
        print_success(
            f"Reset listener template option '{option_name}' to its default value '{option['value']}'",
        )

        return ContinueSignal()
