import asyncio
import uuid
from typing import TYPE_CHECKING, Any

from consortium.api.models.enums import State

if TYPE_CHECKING:
    from consortium.server.remote.remote_listener import RemoteListener
    from consortium.server.remote.remote_listener_template import (
        RemoteListenerTemplate,
    )


# One run of a remote listener: what the provider says about it, for the listener to wait
# for.
class RemoteListenerRun:
    def __init__(
        self,
        listener: RemoteListener,
        listener_template: RemoteListenerTemplate,
        parameters: dict[str, Any],
    ):
        self.run_id = uuid.uuid4()
        self.listener = listener
        self.listener_template = listener_template
        self.parameters = parameters
        loop = asyncio.get_running_loop()
        # Why the provider refused, or None if it accepted.
        self.start_answer: asyncio.Future[str | None] = loop.create_future()
        self.stop_answer: asyncio.Future[str | None] | None = None
        # COMPLETED, STOPPED, CANCELLED or ERRORED, and the message of the error.
        self.finished: asyncio.Future[tuple[State, str]] = loop.create_future()

    def answer_start(self, refusal: str | None, endpoint: str) -> None:
        if refusal is not None:
            self.finish(state=State.ERRORED, error_message=refusal)
        elif not self.start_answer.done():
            self.listener.endpoint = endpoint
            self.start_answer.set_result(None)

    def answer_stop(self, refusal: str | None) -> None:
        is_awaited = self.stop_answer is not None and not self.stop_answer.done()
        if refusal is not None:
            if is_awaited:
                self.stop_answer.set_result(refusal)
        elif is_awaited:
            self.finish(state=State.STOPPED)
        else:
            # The answer came after stop() had given up, so the run was not stopped.
            self.finish(
                state=State.ERRORED,
                error_message="The remote provider ended the listener.",
            )

    def finish(self, state: State, error_message: str = "") -> None:
        if self.finished.done():
            return
        self.finished.set_result((state, error_message))
        if not self.start_answer.done():
            self.start_answer.set_result(
                error_message or "The remote provider ended the listener at once."
            )
        # There is nothing left to stop.
        if self.stop_answer is not None and not self.stop_answer.done():
            self.stop_answer.set_result(None)
