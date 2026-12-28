import asyncio
import copy
import uuid
from typing import TYPE_CHECKING, Any

from loguru import logger
from pydantic import JsonValue

from consortium.api.models.enums import State
from consortium.framework._core.event_logging.event_log import EventLog
from consortium.framework._core.event_logging.event_logger import EventLogger
from consortium.framework._core.logger_type import LoggerType
from consortium.framework._core.runnables import (
    RunnableLifeCycle,
    RunnableLifeCycleExceptions,
    RunnableLifeCyclePhase,
)
from consortium.framework._core.utils import (
    generate_random_human_readable_name,
    utc_now,
)
from consortium.framework.framework_exceptions.agent_generators_framework_exceptions import (
    AgentGeneratorAlreadyRunningError,
    AgentGeneratorFatalError,
    AgentGeneratorNotRunningError,
    AgentGeneratorRuntimeError,
    AgentGeneratorStartError,
    AgentGeneratorStopError,
)
from consortium.framework.framework_exceptions.agent_templates_framework_exceptions import (
    AgentTemplateOptionError,
)
from consortium.framework.signal_exceptions import (
    _runnable_signal_exceptions as sig_excs,
)
from consortium.server.remote.remote_agent_generator_run import (
    RemoteAgentGeneratorBuildStep,
    RemoteAgentGeneratorRun,
)

if TYPE_CHECKING:
    from consortium.server.remote.remote_agent_template import RemoteAgentTemplate

_START_ANSWER_TIMEOUT_SECONDS = 10.0


# Has the interface of a BaseAgentGenerator, but its provider does the work.
class RemoteAgentGenerator(RunnableLifeCycle):
    _runnable_life_cycle_exceptions = RunnableLifeCycleExceptions(
        start=AgentGeneratorStartError,
        stop=AgentGeneratorStopError,
        runtime=AgentGeneratorRuntimeError,
        fatal=AgentGeneratorFatalError,
        not_running=AgentGeneratorNotRunningError,
        already_running=AgentGeneratorAlreadyRunningError,
    )

    def __init__(
        self,
        creating_agent_template: RemoteAgentTemplate,
        name: str | None,
        description: str,
        parameters: dict[str, Any],
    ):
        self.creating_agent_template = creating_agent_template
        self.name = generate_random_human_readable_name() if name is None else name
        self.description = description
        self.parameters = parameters
        self.agent_generator_id = uuid.uuid4()
        self.datetime_created = utc_now()
        self.agent_generator_build_steps = self._create_build_steps()
        self.logger = logger.bind(
            logger_name=f"Agent Generator {self}",
            logger_type=LoggerType.AGENT_GENERATOR_LOGGER,
        )
        self._event_log = EventLog(subject_id=self.agent_generator_id)
        self.event_logger = EventLogger(
            store=self._event_log,
            system_logger=self.logger,
        )
        # Set by each start, before anything reads it.
        self._run: RemoteAgentGeneratorRun
        super().__init__()

    def __str__(self) -> str:
        return f"'{self.name}' ({self.agent_generator_id})"

    def __repr__(self) -> str:
        return (
            f"RemoteAgentGenerator("
            f"name={self.name!r}, "
            f"description={self.description!r}, "
            f"parameters={self.parameters!r}"
            f")"
        )

    @property
    def agent_type(self) -> str:
        return self.creating_agent_template.agent_type

    @property
    def compatible_listener_types(self) -> set[str]:
        return self.creating_agent_template.compatible_listener_types

    def _create_build_steps(self) -> list[RemoteAgentGeneratorBuildStep]:
        return [
            RemoteAgentGeneratorBuildStep(name=name, description=description)
            for name, description in self.creating_agent_template.build_steps.items()
        ]

    async def on_started(self) -> None:
        # The provider may have reconnected since the last run, with a new template.
        agent_template = self.creating_agent_template.get_current()
        if agent_template is None:
            raise sig_excs.RunnableStartError(
                message=(
                    f"No remote provider with the agent template "
                    f"'{self.creating_agent_template.label}' is connected."
                )
            )
        # Kept even if the parameters do not fit it, so they can be updated to fit.
        self.creating_agent_template = agent_template
        try:
            self.parameters = agent_template.resolve_parameters(
                parameters=self.parameters
            )
        except AgentTemplateOptionError as exc:
            raise sig_excs.RunnableStartError(message=exc.message) from None

        self.agent_generator_build_steps = self._create_build_steps()
        await self.event_logger.clear_progress()
        self._run = run = RemoteAgentGeneratorRun(
            agent_template=agent_template,
            parameters=self.parameters,
            payload_id=agent_template.reserve_payload_id(),
            build_steps=self.agent_generator_build_steps,
            event_logger=self.event_logger,
        )
        remote_provider = agent_template.remote_provider
        remote_provider.start_agent_generator_run(run=run)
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
                remote_provider.close_agent_generator_run(run=run)

    async def on_running(self) -> None:
        run = self._run
        # What it stays if this is cancelled.
        state, error_message = State.CANCELLED, ""
        try:
            # Unlike awaiting the future, this does not cancel it.
            await asyncio.wait([run.finished])
            state, error_message = run.finished.result()
        # Here and not in on_cancelled(), which does not run if the cancel() is itself
        # cancelled.
        finally:
            for build_step in run.build_steps:
                if build_step.status.state is State.RUNNING:
                    build_step.update(state=state, error_message=error_message)
            self.creating_agent_template.remote_provider.close_agent_generator_run(
                run=run
            )
        if state is State.ERRORED:
            raise sig_excs.RunnableRuntimeError(message=error_message)

    async def on_completed(self) -> None:
        await self.event_logger.update_progress(
            message="All build steps completed", percent_complete=100.0
        )
        await self.event_logger.success("All build steps completed successfully")

    # The service that stops a generator limits how long this may take.
    async def on_stopped(self) -> None:
        refusal = (
            await self.creating_agent_template.remote_provider.stop_agent_generator_run(
                run=self._run
            )
        )
        if refusal is not None:
            raise sig_excs.RunnableStopError(message=refusal)

    async def on_cancelled(self) -> None:
        pass

    async def on_errored(self, error: AgentGeneratorRuntimeError) -> None:
        await self.event_logger.failure(str(error))

    async def on_fatal(self, exc: Exception, phase: RunnableLifeCyclePhase) -> None:
        self.logger.opt(exception=exc).error(
            "Fatal error occurred within agent generator {} ({})", self, phase
        )

    def to_json(
        self,
        limit: int = 10,
        offset: int | None = None,
        include_event_log_entries: bool = True,
    ) -> dict[str, JsonValue]:
        return {
            "agent_generator_id": str(self.agent_generator_id),
            "name": self.name,
            "description": self.description,
            "parameters": copy.deepcopy(self.parameters),
            "status": self.status.to_json(),
            "event_log": self._event_log.to_json(
                limit=limit, offset=offset, include_entries=include_event_log_entries
            ),
            "datetime_created": self.datetime_created.isoformat(),
            "agent_generator_build_steps": [
                build_step.to_json() for build_step in self.agent_generator_build_steps
            ],
            "agent_type": self.agent_type,
            "compatible_listener_types": list(self.compatible_listener_types),
            "creating_agent_template": self.creating_agent_template.to_json_reference(),
        }

    def to_json_reference(self) -> dict[str, JsonValue]:
        return {
            "agent_generator_id": str(self.agent_generator_id),
            "name": self.name,
            "agent_type": self.agent_type,
        }
