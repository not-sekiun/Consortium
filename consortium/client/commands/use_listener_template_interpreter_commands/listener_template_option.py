from consortium.client.commands.base_commands import BaseTemplateOptionCommand
from consortium.client.models.context_models import UseListenerTemplateContext
from consortium.client.models.template_models import TemplateInUse
from consortium.client.utils.formatter_utils import format_argparse_epilog


class ListenerTemplateOptionCommand(
    BaseTemplateOptionCommand[UseListenerTemplateContext]
):
    description = (
        "Manage the current listener template's options through its sub-commands"
    )
    epilog = format_argparse_epilog(
        """
        Examples:
          option list
          option info local_host

        Notes:
          Every sub-command carries its own help, for example:
            option info --help
        """,
    )
    group = "Listener Template Management Commands"
    template_kind = "listener template"
    template_title = "Listener Template"
    example_option_name = "local_host"

    def _get_template(self, context: UseListenerTemplateContext) -> TemplateInUse:
        return context.listener_template
