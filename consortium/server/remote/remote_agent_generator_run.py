import asyncio
import uuid
from datetime import datetime
from typing import TYPE_CHECKING, Any

from pydantic import JsonValue

from consortium.api.models.enums import State
from consortium.framework._core.event_logging.event_logger import EventLogger
from consortium.framework._core.runnables.runnable_status import Status
from consortium.framework._core.utils import utc_now
from consortium.framework.framework_exceptions.agent_generators_framework_exceptions import (
    AgentGeneratorBuildStepRuntimeError,
)

if TYPE_CHECKING:
    from consortium.server.remote.remote_agent_template import RemoteAgentTemplate


# What a provider reports of one of its build steps. The step itself runs over there.
class RemoteAgentGeneratorBuildStep:
    def __init__(self, name: str, description: str):
        self.name = name
        self.description = description
        self.datetime_started: datetime | None = None
        self.datetime_stopped: datetime | None = None
        self.status = Status()

    def __str__(self) -> str:
        return f"'{self.name}'"

    @property
    def time_elapsed_in_seconds(self) -> float | None:
        if self.datetime_started and self.datetime_stopped:
            return (self.datetime_stopped - self.datetime_started).total_seconds()
        return None

    # Sets the state without the transitions of a runnable: a provider may well report a
    # step twice, or only that it is done.
    def update(self, state: State, error_message: str) -> None:
        now = utc_now()
        if state is State.RUNNING:
            self.datetime_started = now
            self.datetime_stopped = None
        else:
            self.datetime_started = self.datetime_started or now
            self.datetime_stopped = now
        self.status.state = state
        self.status.error = (
            AgentGeneratorBuildStepRuntimeError(
                runnable_str=str(self), error_message=error_message, detail={}
            )
            if state is State.ERRORED
            else None
        )

    def to_json(self) -> dict[str, JsonValue]:
        return {
            "name": self.name,
            "description": self.description,
            "datetime_started": self.datetime_started.isoformat()
            if self.datetime_started
            else None,
            "datetime_stopped": self.datetime_stopped.isoformat()
            if self.datetime_stopped
            else None,
            "time_elapsed_in_seconds": self.time_elapsed_in_seconds,
            "status": self.status.to_json(),
        }


# One run of a remote agent generator: what the provider says about it, for the generator
# to wait for.
class RemoteAgentGeneratorRun:
    def __init__(
        self,
        agent_template: RemoteAgentTemplate,
        parameters: dict[str, Any],
        payload_id: uuid.UUID,
        build_steps: list[RemoteAgentGeneratorBuildStep],
        event_logger: EventLogger,
    ):
        self.run_id = uuid.uuid4()
        self.agent_template = agent_template
        self.parameters = parameters
        self.payload_id = payload_id
        self.build_steps = build_steps
        self.event_logger = event_logger
        loop = asyncio.get_running_loop()
        # Why the provider refused, or None if it accepted.
        self.start_answer: asyncio.Future[str | None] = loop.create_future()
        self.stop_answer: asyncio.Future[str | None] | None = None
        # COMPLETED, STOPPED or ERRORED, and the message of the error.
        self.finished: asyncio.Future[tuple[State, str]] = loop.create_future()

    def answer_start(self, refusal: str | None) -> None:
        if refusal is not None:
            self.finish(state=State.ERRORED, error_message=refusal)
        elif not self.start_answer.done():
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
                error_message="The remote provider ended the agent generator.",
            )

    def finish(self, state: State, error_message: str = "") -> None:
        if self.finished.done():
            return
        self.finished.set_result((state, error_message))
        if not self.start_answer.done():
            self.start_answer.set_result(
                error_message
                or "The remote provider ended the agent generator at once."
            )
        # There is nothing left to stop.
        if self.stop_answer is not None and not self.stop_answer.done():
            self.stop_answer.set_result(None)

    async def update_step(
        self, step_name: str, state: State, error_message: str
    ) -> None:
        for build_step in self.build_steps:
            if build_step.name == step_name:
                build_step.update(state=state, error_message=error_message)
                return
        await self.event_logger.warning(
            f"The remote provider reported on a build step that its template does not "
            f"have: '{step_name}'."
        )

    async def update_progress(self, message: str, percent_complete: float) -> None:
        try:
            await self.event_logger.update_progress(
                message=message, percent_complete=percent_complete
            )
        except ValueError as exc:
            await self.event_logger.warning(
                f"The remote provider reported a progress that is not valid: {exc}."
            )
