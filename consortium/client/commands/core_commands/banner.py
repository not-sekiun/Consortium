from consortium.client.models.context_models import AnyContext, ConnectedContext
from consortium.client.models.interpreter_signal_models import (
    ContinueSignal,
    InterpreterSignal,
)
from consortium.client.repl_interface.base_command import BaseCommand
from consortium.client.utils.banner_command_utils import display_banner
from consortium.client.utils.formatter_utils import format_argparse_epilog


class BannerCommand(BaseCommand[AnyContext]):
    name = "banner"
    description = "Display a banner with information about the Consortium framework"
    epilog = format_argparse_epilog(
        """
        Examples:
          banner
        """,
    )

    async def run(
        self,
        context: AnyContext,
    ) -> InterpreterSignal:
        await display_banner(
            rest_api=context.client_session.rest_api
            if isinstance(context, ConnectedContext)
            else None
        )

        return ContinueSignal()
