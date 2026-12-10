from consortium.client.commands.base_commands import BaseTemplateOptionCommand
from consortium.client.models.context_models import UseAgentTemplateContext
from consortium.client.models.template_models import TemplateInUse
from consortium.client.utils.formatter_utils import format_argparse_epilog


class AgentTemplateOptionCommand(BaseTemplateOptionCommand[UseAgentTemplateContext]):
    description = "Manage the current agent template's options through its sub-commands"
    epilog = format_argparse_epilog(
        """
        Examples:
          option list
          option info remote_host

        Notes:
          Every sub-command carries its own help, for example:
            option info --help
        """,
    )
    group = "Agent Template Management Commands"
    template_kind = "agent template"
    template_title = "Agent Template"
    example_option_name = "remote_host"

    def _get_template(self, context: UseAgentTemplateContext) -> TemplateInUse:
        return context.agent_template
