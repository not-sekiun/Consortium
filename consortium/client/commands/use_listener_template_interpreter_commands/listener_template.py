from argparse import Namespace

from consortium.client.commands.listeners_interpreter_commands import (
    ListenerTemplateCommand as ListenersInterpreterListenerTemplateCommand,
)
from consortium.client.models.context_models import UseListenerTemplateContext


class ListenerTemplateCommand(
    ListenersInterpreterListenerTemplateCommand[UseListenerTemplateContext]
):
    epilog = ListenersInterpreterListenerTemplateCommand._SCOPED_EPILOG
    template_id_nargs = "?"
    use_current_template = True

    # Always retrieve template info from the server rather than cached state because
    # the set of loaded compatible agent templates may have changed.
    async def _resolve_template_id(
        self,
        parsed_args: Namespace,
        context: UseListenerTemplateContext,
    ) -> str | None:
        if parsed_args.listener_template_id is None:
            return str(context.listener_template.template_id)
        return await super()._resolve_template_id(
            parsed_args=parsed_args,
            context=context,
        )
