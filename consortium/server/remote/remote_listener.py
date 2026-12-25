import asyncio
from typing import TYPE_CHECKING

from consortium.api.models.enums import State
from consortium.framework.framework_exceptions.listener_templates_framework_exceptions import (
    ListenerTemplateOptionError,
)
from consortium.framework.listeners import BaseListener
from consortium.framework.signal_exceptions import (
    _runnable_signal_exceptions as sig_excs,
)
from consortium.server.remote.remote_listener_run import RemoteListenerRun

if TYPE_CHECKING:
    from consortium.server.remote.remote_listener_template import (
        RemoteListenerTemplate,
    )

_START_ANSWER_TIMEOUT_SECONDS = 10.0


# A listener whose provider talks to the agents. Its endpoint is what the provider last
# answered a start with.
class RemoteListener(BaseListener):
    creating_listener_template: RemoteListenerTemplate

    # Set by each start, before anything reads it.
    _run: RemoteListenerRun

    async def on_started(self) -> None:
        # The provider may have reconnected since the last run, with a new template.
        listener_template = self.creating_listener_template.get_current()
        if listener_template is None:
            raise sig_excs.RunnableStartError(
                message=(
                    f"No remote provider with the listener template "
                    f"'{self.creating_listener_template.label}' is connected."
                )
            )
        # Kept even if the parameters do not fit it, so they can be updated to fit.
        self.creating_listener_template = listener_template
        try:
            self.parameters = listener_template.resolve_parameters(
                parameters=self.parameters
            )
        except ListenerTemplateOptionError as exc:
            raise sig_excs.RunnableStartError(message=exc.message) from None

        self._run = run = RemoteListenerRun(
            listener=self,
            listener_template=listener_template,
            parameters=self.parameters,
        )
        remote_provider = listener_template.remote_provider
        remote_provider.start_listener_run(run=run)
        is_accepted = False
        try:
            async with asyncio.timeout(_START_ANSWER_TIMEOUT_SECONDS):
                refusal = await run.start_answer
            if refusal is not None:
                raise sig_excs.RunnableStartError(message=refusal)
            is_accepted = True
        except TimeoutError:
            raise sig_excs.RunnableStartError(
                message=(
                    f"The remote provider did not answer within "
                    f"{_START_ANSWER_TIMEOUT_SECONDS:g} seconds."
                )
            ) from None
        finally:
            # on_running(), which closes the run otherwise, will not run.
            if not is_accepted:
                remote_provider.close_listener_run(run=run)

    async def on_running(self) -> None:
        run = self._run
        try:
            # Unlike awaiting the future, this does not cancel it.
            await asyncio.wait([run.finished])
            state, error_message = run.finished.result()
        # Here and not in on_cancelled(), which does not run if the cancel() is itself
        # cancelled.
        finally:
            self.creating_listener_template.remote_provider.close_listener_run(run=run)
        if state is State.ERRORED:
            raise sig_excs.RunnableRuntimeError(message=error_message)

    # The service that stops a listener limits how long this may take.
    async def on_stopped(self) -> None:
        refusal = (
            await self.creating_listener_template.remote_provider.stop_listener_run(
                run=self._run
            )
        )
        if refusal is not None:
            raise sig_excs.RunnableStopError(message=refusal)
