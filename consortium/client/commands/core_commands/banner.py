from consortium.client.models.context_models import AnyContext, ConnectedContext
from consortium.client.models.interpreter_signal_models import (
    ContinueSignal,
    InterpreterSignal,
)
from consortium.client.repl_interface.base_command import BaseCommand
from consortium.client.ui.banner import display_banner
from consortium.client.ui.formatters import format_argparse_epilog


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
