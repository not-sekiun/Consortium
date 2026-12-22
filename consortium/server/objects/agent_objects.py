import asyncio
import copy
import itertools
import uuid
from collections.abc import AsyncGenerator, Awaitable, Callable, Iterable
from typing import TYPE_CHECKING, Any, get_type_hints

from loguru import logger
from pydantic import UUID4, BaseModel, JsonValue, ValidationError, field_validator
from pydantic_core import to_json

from consortium.api.models.enums import AgentStatus, EventLogEntryType, TaskState
from consortium.framework._core.event_logging.event_logger import EventLogger
from consortium.framework._core.extensions import construct_bound
from consortium.framework._core.runnables import (
    State,
)
from consortium.framework._core.utils import (
    generate_random_human_readable_name,
    utc_now,
)
from consortium.framework.agents import BaseAgentCapability, TaskInputMessageModel
from consortium.framework.agents._task_messages_queue import END_OF_STREAM
from consortium.framework.agents.agent_message_models import (
    TaskLaunchMessageModel,
    TaskOutputMessageModel,
)
from consortium.framework.agents.agent_outcomes import Failure, Success
from consortium.framework.agents.base_agent_capability import AgentCapabilityPhase
from consortium.framework.event_hooks import EventType
from consortium.framework.framework_exceptions.agent_capabilities_framework_exceptions import (
    AgentCapabilityExecutionError,
    AgentCapabilityFatalError,
    AgentCapabilityLaunchError,
    AgentCapabilityTaskHandlerError,
)
from consortium.framework.framework_exceptions.options_framework_exceptions import (
    OptionValueValidationError as OptionValueValidationFrameworkError,
)
from consortium.framework.listeners import BaseListener
from consortium.framework.signal_exceptions.agent_capabilties_signal_exception import (
    AgentCapabilityExecutionError as AgentCapabilityExecutionSignalError,
    AgentCapabilityLaunchError as AgentCapabilityLaunchSignalError,
)
from consortium.framework.signal_exceptions.options_signal_exceptions import (
    OptionValueValidationError as OptionValueValidationSignalError,
)
from consortium.server.exceptions.infrastructure_exceptions.database_exceptions import (
    BaseDatabaseError,
)
from consortium.server.exceptions.object_exceptions.agent_object_exceptions import (
    AgentCapabilityNotFoundError,
    AgentCapabilityOptionNotFoundError,
    AgentCapabilityOptionValueValidationError,
    AgentCapabilityValidatingFunctionError,
    AgentCreationParameterTypeError,
    AgentTaskNotFoundError,
    AgentTypeResolutionError,
    MissingRequiredAgentCapabilityOptionError,
)
from consortium.server.exceptions.service_exceptions.agent_handlers_service_exceptions import (
    AgentHandlerNotFoundError,
)
from consortium.server.exceptions.service_exceptions.agents_service_exceptions import (
    AgentNotFoundError,
)
from consortium.server.exceptions.service_exceptions.listeners_service_exceptions import (
    ListenerNotFoundError,
)
from consortium.server.exceptions.service_exceptions.repository_service_exceptions import (
    ResourceNotFoundError,
)
from consortium.server.exceptions.service_exceptions.tasks_service_exceptions import (
    TaskNotFoundError,
    TasksDatabaseError,
)
from consortium.server.models.logging_models import LoggerType
from consortium.server.objects.task_objects import Task, TaskErrorRecord
from consortium.server.objects.task_runtime import TaskRuntime
from consortium.server.utils.background_task_utils import run_async_background_task
from consortium.server.utils.uuid_utils import normalize_uuid

if TYPE_CHECKING:
    from consortium.server.database.tasks_database import TaskCompletionResult
    from consortium.server.services.agent_handlers_service import AgentHandlersService
    from consortium.server.services.events_service import EventsService
    from consortium.server.services.listeners_service import ListenersService
    from consortium.server.services.payloads_service import PayloadsService
    from consortium.server.services.task_runtime_service import TaskRuntimeService
    from consortium.server.services.tasks_service import TasksService


# Seconds between attempts to save a task's outcome. A short database outage must not cost
# a finished task its result.
_COMPLETION_RETRY_DELAYS = (0.5, 1.0, 2.0, 4.0)
# Once those run out the outcome is replaced by a generic error, which is retried at this
# interval until it is saved: giving up would leave a RUNNING task that nothing is running
# and that cannot be deleted.
_COMPLETION_FALLBACK_RETRY_DELAY = 30.0


def _contains_database_error(exc: BaseException) -> bool:
    """Returns True if `exc` is or wraps a database error (including inside groups)."""
    stack: list[BaseException] = [exc]
    seen: set[int] = set()
    while stack:
        current = stack.pop()
        obj_id = id(current)
        if obj_id in seen:
            continue
        seen.add(obj_id)
        if isinstance(current, (BaseDatabaseError, TasksDatabaseError)):
            return True
        if isinstance(current, BaseExceptionGroup):
            stack.extend(current.exceptions)
        if current.__cause__ is not None:
            stack.append(current.__cause__)
        if current.__context__ is not None:
            stack.append(current.__context__)
    return False


class _AgentParametersModel(BaseModel):
    listener_id: UUID4
    payload_id: UUID4 | None
    agent_type: str | None
    name: str | None
    description: str
    endpoint: str
    user: str | None
    is_admin: bool | None
    os: str | None
    version: str | None
    arch: str | None
    pid: int | None
    locale: str | None
    remote_ip: str | None
    local_ip: str | None
    hostname: str | None
    agent_data: dict[str, JsonValue]

    # Half of a surrogate pair passes for a string, but an agent with one could not be sent
    # to any client.
    @field_validator("*")
    @classmethod
    def _require_encodable(cls, value: Any) -> Any:
        to_json(value)
        return value


class Agent:
    def __init__(
        self,
        events_service: EventsService,
        tasks_service: TasksService,
        task_runtime_service: TaskRuntimeService,
        listeners_service: ListenersService,
        payloads_service: PayloadsService,
        agent_handlers_service: AgentHandlersService,
        listener_id: str | uuid.UUID,
        payload_id: str | uuid.UUID | None = None,
        agent_type: str | None = None,
        name: str | None = None,
        description: str = "",
        endpoint: str = "",
        user: str | None = None,
        is_admin: bool | None = None,
        os: str | None = None,
        version: str | None = None,
        arch: str | None = None,
        pid: int | None = None,
        locale: str | None = None,
        remote_ip: str | None = None,
        local_ip: str | None = None,
        hostname: str | None = None,
        agent_data: dict[str, Any] | None = None,
    ):
        if agent_data is None:
            agent_data = {}

        try:
            _AgentParametersModel(
                listener_id=listener_id,
                payload_id=payload_id,
                agent_type=agent_type,
                name=name,
                description=description,
                endpoint=endpoint,
                user=user,
                is_admin=is_admin,
                os=os,
                version=version,
                arch=arch,
                pid=pid,
                locale=locale,
                remote_ip=remote_ip,
                local_ip=local_ip,
                hostname=hostname,
                agent_data=agent_data,
            )
        except ValidationError as exc:
            raise AgentCreationParameterTypeError(
                parameter_name=str(exc.errors()[0]["loc"][0]),
                parameter_type=get_type_hints(_AgentParametersModel)[
                    exc.errors()[0]["loc"][0]
                ],
            ) from None

        # Check if the provided listener ID corresponds to an existing listener. This
        # will raise `ListenerNotFoundError` if it does not.
        listeners_service.get_listener_by_listener_id(listener_id=listener_id)
        # Store the listener ID privately we reference the listener via a property to
        # always get the latest state of the listener.
        self._listener_id = listener_id

        self.agent_id = uuid.uuid4()

        # An agent must have an agent type to be able to be tasked and receive results.
        # if no agent type identifier is provided via either the payload ID or the agent
        # type name then we cannot resolve the agent type and must not allow the agent
        # to exist.
        if payload_id is None and agent_type is None:
            raise AgentTypeResolutionError._due_to_no_identifier_provided()
        # The payload records the agent type of the template that built it.
        if payload_id is not None:
            payload_id = normalize_uuid(value=payload_id)

            try:
                payload = payloads_service.get_payload_by_resource_id(
                    resource_id=payload_id
                )
            except ResourceNotFoundError:
                raise AgentTypeResolutionError._due_to_payload_not_found_error(
                    payload_id=payload_id,
                ) from None
            # An agent type given alongside the payload takes precedence over it.
            if agent_type is None:
                agent_type = payload.agent_type
        # The handler is kept for the life of the agent, so the agent can still be tasked
        # if its handler is unloaded.
        try:
            self._agent_handler = (
                agent_handlers_service.get_agent_handler_by_agent_type(
                    agent_type=agent_type,
                )
            )
        except AgentHandlerNotFoundError:
            raise AgentTypeResolutionError._due_to_agent_type_not_found_error(
                agent_type_name=agent_type,
            ) from None

        self.agent_type = agent_type
        self.payload_id = payload_id
        self.name = generate_random_human_readable_name() if name is None else name
        self.description = description
        self.endpoint = endpoint
        self.user = user
        self.is_admin = is_admin
        self.os = os
        self.version = version
        self.arch = arch
        self.pid = pid
        self.locale = locale
        self.remote_ip = remote_ip
        self.local_ip = local_ip
        self.hostname = hostname
        self.agent_data = agent_data

        self.logger = logger.bind(
            logger_name=f"Agent {self}",
            logger_type=LoggerType.AGENT_LOGGER,
        )
        self.datetime_first_checked_in = utc_now()
        self.datetime_last_checked_in = utc_now()

        self._events_service = events_service
        self._tasks_service = tasks_service
        self._task_runtime_service = task_runtime_service
        self._listeners_service = listeners_service
        # By default, agents are considered ACTIVE when created. `self._status` is used
        # to track the reported status of the agent while the framework may
        # automatically infer other statuses such as ORPHANED or UNREACHABLE based on
        # the state of the attached listener. Even if an agent was marked as ACTIVE or
        # INACTIVE by the listener, the moment it is not running or deleted, the agent
        # state will be ORPHANED or UNREACHABLE respectively.
        self._status = AgentStatus.ACTIVE
        # Fired when a new task is started (specifically after its runtime is attached
        # to the registry). This is used specifically and only to wake up
        # self.get_next_task_message_sequential() when it is called with a timeout of
        # `None` while there are no readable outboxes since it will block indefinitely
        # until the first valid task message can be pulled out
        self._new_task_started_event = asyncio.Event()
        # Shared across all of this agent's capability outboxes: every successful put on
        # an outbox notifies this condition. get_next_task_message_any waits on it to be
        # woken the moment any running capability produces a message, then scans the
        # outboxes in insertion order for the first one with a pending message.
        self._outbox_activity = asyncio.Condition()
        # Set synchronously by AgentsService when this agent is removed (deregistered or
        # deleted) so a concurrent submit_task awaiting SQL insertion detects removal
        # before starting a capability or attaching a runtime.
        self._removed = False

    def __repr__(self) -> str:
        return (
            f"Agent("
            f"agent_type={self.agent_type!r}, "
            f"name={self.name!r}, "
            f"description={self.description!r}, "
            f"endpoint={self.endpoint!r}, "
            f"user={self.user!r}, "
            f"is_admin={self.is_admin!r}, "
            f"os={self.os!r}, "
            f"version={self.version!r}, "
            f"arch={self.arch!r}, "
            f"pid={self.pid!r}, "
            f"locale={self.locale!r}, "
            f"remote_ip={self.remote_ip!r}, "
            f"local_ip={self.local_ip!r}, "
            f"agent_data={self.agent_data!r}"
            f")"
        )

    def __str__(self) -> str:
        return f"'{self.name}' ({self.agent_id})"

    @property
    def connected_listener(self) -> BaseListener | None:
        if self._listener_id is None:
            return None

        try:
            return self._listeners_service.get_listener_by_listener_id(
                listener_id=self._listener_id
            )
        except ListenerNotFoundError:
            # Listener was deleted, clear the reference to prevent repeated querying
            # of the non-existent listener.
            self._listener_id = None
            return None

    @property
    def status(self) -> AgentStatus:
        if self._listener_id is None:
            return AgentStatus.UNREACHABLE
        try:
            listener = self._listeners_service.get_listener_by_listener_id(
                listener_id=self._listener_id
            )
        except ListenerNotFoundError:
            # Listener was deleted, clear the reference to prevent repeated querying
            # of the non-existent listener.
            self._listener_id = None
            return AgentStatus.UNREACHABLE

        if listener.status.state != State.RUNNING:
            # When the listener is not running we consider the agent to be ORPHANED.
            # When the listener comes back online the agent is considered INACTIVE until
            # the listener explicitly marks it as ACTIVE again OR the agent checks in
            # again at which point the `agents_service.check_in_agent_by_agent_id`
            # method will mark the agent as ACTIVE again.
            self._status = AgentStatus.INACTIVE
            return AgentStatus.ORPHANED

        return self._status

    async def submit_task(self, command: str, arguments: dict[str, JsonValue]) -> Task:
        """Validate a tasking, start its capability and register the resulting task.

        Args:
            command: The name of the capability to run, matched against the capabilities
                of this agent's handler.
            arguments: The arguments to run the capability with, keyed by option name.
                Omitted optional options are filled in from their declared defaults. The
                provided dictionary is not mutated.

        Returns:
            The registered task, QUEUED with its capability started.

        Raises:
            AgentCapabilityNotFoundError: If command does not name a capability of this
                agent's handler.
            MissingRequiredAgentCapabilityOptionError: If a required option is absent
                from arguments.
            AgentCapabilityOptionNotFoundError: If arguments contains an unknown option
                name.
            AgentCapabilityOptionValueValidationError: If an argument value fails type or
                constraint validation.
            AgentCapabilityValidatingFunctionError: If the capability's validating
                function rejects the resolved argument set.
        """
        # Validation runs before the task is constructed, so a rejected tasking was
        # never queued and leaves nothing behind: no task ID is minted, no record is
        # registered and no event is emitted. Every exception documented above escapes
        # from here, which is what lets the API answer a bad tasking with a 422 rather
        # than a task the operator then has to inspect to discover it never ran.
        if command not in self._agent_handler.capabilities:
            raise AgentCapabilityNotFoundError(
                command=command,
                agent_str=str(self),
                agent_type_str=self.agent_type,
            )

        agent_capability = self._agent_handler.capabilities[command]

        # Check for missing required options before filling in defaults, so that a
        # required option with default_value=None is caught rather than silently
        # accepted. This mirrors the ordering the listener and agent template option
        # resolution uses.
        for option_name, option in agent_capability.options.items():
            if option.required and option_name not in arguments:
                raise MissingRequiredAgentCapabilityOptionError(
                    agent_str=str(self),
                    agent_capability_name=agent_capability.name,
                    option_name=option_name,
                )

        # Fill in default option values for options that were not provided in the
        # arguments dictionary. For options that do not have a default value
        # they fill in as `None`. Copied, as a validating function or the capability may
        # change them.
        resolved_arguments: dict[str, JsonValue] = copy.deepcopy(arguments)
        for option_name, option in agent_capability.options.items():
            if option_name not in resolved_arguments:
                resolved_arguments[option_name] = copy.deepcopy(option.default_value)

        # Validate entire constructed argument set.
        for option_name, value in resolved_arguments.items():
            if option_name not in agent_capability.options:
                raise AgentCapabilityOptionNotFoundError(
                    command=agent_capability.name,
                    option_name=option_name,
                    agent_str=str(self),
                    agent_type_str=self.agent_type,
                )
            try:
                option = agent_capability.options[option_name]
                # Allow `None` only for optional options without a concrete default
                if (
                    value is None
                    and not option.required
                    and option.default_value is None
                ):
                    continue
                option.validate_value(value)
            except OptionValueValidationFrameworkError as exc:
                raise AgentCapabilityOptionValueValidationError(
                    option_name=option_name,
                    option_value=value,
                    agent_str=str(self),
                    error_message=str(exc),
                    detail=exc.detail,
                ) from None

        # Run validation function on the entire set of arguments if one was provided.
        if agent_capability.validating_function:
            try:
                agent_capability.validating_function(resolved_arguments)
            except OptionValueValidationSignalError as exc:
                raise AgentCapabilityValidatingFunctionError(
                    agent_str=str(self),
                    command=agent_capability.name,
                    error_message=exc.message,
                    detail=exc.detail,
                ) from None

        # Refuse submission up front if this agent has already been removed.
        if self._removed:
            raise AgentNotFoundError(agent_id=str(self.agent_id))

        # 1. Insert the QUEUED task row in SQL first so the capability's event logger
        #    and handler always have a persisted parent row to write against.
        #    Pre-allocate `task_id` so if this coroutine is cancelled while SQLAlchemy
        #    shields the commit (leaving the row committed despite CancelledError), we
        #    can still compensate and avoid an orphaned QUEUED row.
        task_id = uuid.uuid4()
        try:
            task = await self._tasks_service._create_task(
                task_id=task_id,
                agent_id=self.agent_id,
                command=command,
                arguments=resolved_arguments,
            )
        except asyncio.CancelledError:
            cancel_message = "Task submission was cancelled before it could start."

            async def _cleanup_cancelled_submission() -> None:
                try:
                    await self._tasks_service._complete_task(
                        task_id=task_id,
                        state=TaskState.ERRORED,
                        error=TaskErrorRecord.from_framework_error(
                            error=AgentCapabilityExecutionError(
                                agent_capability_name=agent_capability.name,
                                error_message=cancel_message,
                            )
                        ),
                        event_type=EventLogEntryType.ERROR,
                        entry_message=cancel_message,
                        entry_data={"agent_id": str(self.agent_id)},
                    )
                except TasksDatabaseError as db_exc:
                    self.logger.error(
                        "Failed to clean up cancelled task submission {}: {}",
                        task_id,
                        db_exc,
                    )

            run_async_background_task(coroutine=_cleanup_cancelled_submission())
            raise

        # 2. Recheck `_removed` synchronously after the insert commits. If agent
        #    teardown popped this agent while the insert was in flight, complete the
        #    row as ERRORED (safe 0-row no-op if teardown's bulk update already did)
        #    and refuse to start a capability or attach a runtime.
        if self._removed:
            removal_message = (
                "The owning agent was removed before this task could start."
            )
            await self._tasks_service._complete_task(
                task_id=task.task_id,
                state=TaskState.ERRORED,
                error=TaskErrorRecord.from_framework_error(
                    error=AgentCapabilityExecutionError(
                        agent_capability_name=agent_capability.name,
                        error_message=removal_message,
                    )
                ),
                event_type=EventLogEntryType.ERROR,
                entry_message=removal_message,
                entry_data={"agent_id": str(self.agent_id)},
            )
            raise AgentNotFoundError(agent_id=str(self.agent_id))

        # 3. Start the capability (synchronously attaches runtime with no await before
        #    attachment). If construction fails, mark the row ERRORED and re-raise.
        await self._start_agent_capability(
            agent_capability=agent_capability,
            task=task,
        )

        # Signalled only once the record and runtime exist so a woken muxer resolves it.
        self._new_task_started_event.set()

        return task

    async def get_next_task_message_by_task_id(
        self,
        task_id: str | uuid.UUID,
        timeout: float | None = None,
    ) -> TaskLaunchMessageModel | TaskInputMessageModel | None | object:
        """Get the next task message produced by the capability for the specified task.

        Reads follow the registered runtime's outbox lifecycle, not the capability's: a
        capability may stream messages and then exit, and those buffered messages must
        remain readable until drained.

        Returns the next task message, or `None` when `timeout` elapses with nothing
        available (a transient "nothing yet, poll again" signal). Returns END_OF_STREAM
        once the outbox is exhausted (shut down and fully drained, or never produced), at
        which point the outbox is dropped and every subsequent read returns
        END_OF_STREAM."""
        task = await self.get_task_by_task_id(task_id=task_id)

        # A missing runtime or outbox means it was never produced, was torn down, or has
        # already been fully drained, so the stream is over.
        runtime = self._task_runtime_service.get_task_runtime(task_id=task.task_id)
        if runtime is None or runtime.outbox is None:
            return END_OF_STREAM
        outbox = runtime.outbox

        # Runs while the message is still on the outbox, so a failed query leaves it there
        # for the agent's next poll instead of losing it.
        async def _confirm_delivery(
            task_message: TaskLaunchMessageModel | TaskInputMessageModel,
        ) -> None:
            # The launch message is the first thing a capability puts on its outbox.
            # Collecting it is the point at which the agent has picked up the task, so
            # transition it atomically from QUEUED to RUNNING in SQL.
            if (
                isinstance(task_message, TaskLaunchMessageModel)
                and await self._tasks_service._mark_task_running(task_id=task.task_id)
                is not None
            ):
                return
            # Either not a launch message, or a launch for a task that is no longer
            # QUEUED: a fast capability can complete before its launch message is
            # drained, and that message is still delivered. Only a task deleted while
            # this coroutine was suspended must never deliver output.
            await self.get_task_by_task_id(task_id=task.task_id)

        try:
            task_message = await outbox.get(
                timeout=timeout,
                before_dequeue=_confirm_delivery,
            )
        except AgentTaskNotFoundError:
            return END_OF_STREAM
        except TimeoutError:
            # A timeout means "nothing available yet". We surface it as `None` (distinct
            # from END_OF_STREAM) so callers can tell a transient miss they should poll
            # again from an exhausted stream they should move on from.
            return None

        if task_message is END_OF_STREAM:
            # End of stream: the capability finished and the outbox is fully drained, so
            # drop it. Subsequent reads for this task return END_OF_STREAM.
            self._task_runtime_service.release_outbox(task_id=task.task_id)
            return END_OF_STREAM

        return task_message

    async def _wait_for_a_readable_outbox(
        self, timeout: float | None
    ) -> tuple[bool, float | None]:
        # Block until there is at least one outbox to read from, returning
        # (ready, remaining_timeout). An outbox is readable while its capability is
        # running and remains readable after the capability exits until its buffered
        # messages are drained, so this waits on tracked outboxes (not running
        # capabilities). `timeout` is the total budget for producing the next message,
        # so the time spent waiting for an outbox to appear is deducted from it and the
        # remainder is handed back for the caller to spend waiting on a message.
        if self._task_runtime_service.has_readable_outbox_for_agent(
            agent_id=self.agent_id
        ):
            return True, timeout

        # Always reset the event before waiting on it: it may still be set from an
        # earlier task that has since finished and been drained. Without clearing, a
        # stale set would let us fall through with no outboxes to read. This is safe
        # because we only reach here with no tracked outboxes and there is no await
        # between the emptiness check and the clear.
        self._new_task_started_event.clear()

        if timeout is None:
            await self._new_task_started_event.wait()
            return True, None

        start_time = asyncio.get_running_loop().time()
        try:
            await asyncio.wait_for(self._new_task_started_event.wait(), timeout=timeout)
        except TimeoutError:
            return False, 0.0
        remaining = timeout - (asyncio.get_running_loop().time() - start_time)
        return True, max(remaining, 0.0)

    async def get_next_task_message_sequential(
        self, timeout: float | None = None
    ) -> TaskInputMessageModel | TaskLaunchMessageModel | None:
        """Get the next task message from the earliest tasked outbox, draining it
        completely (including any messages a streamed-and-exited capability left behind)
        before moving on to the next one.

        End of stream is a per-outbox concept, but the set of outboxes this muxes over
        has no collective end (a new task can always start), so this never surfaces
        END_OF_STREAM: when the earliest outbox is exhausted it is dropped and this
        transparently advances to the next one. Returns the next message, or `None` when
        `timeout` elapses with nothing produced."""
        loop = asyncio.get_running_loop()
        deadline = None if timeout is None else loop.time() + timeout

        while True:
            # Clamp to 0.0 rather than early-returning on an exhausted budget: a
            # timeout of 0 must still get one non-blocking poll of the earliest outbox
            # below, and the budget is ultimately enforced by the waits it feeds.
            remaining = None if deadline is None else max(deadline - loop.time(), 0.0)

            ready, remaining = await self._wait_for_a_readable_outbox(timeout=remaining)
            if not ready:
                return None

            # The registry maintains insertion order per agent, so this is the earliest
            # tasked live runtime with a readable outbox.
            task_id = self._task_runtime_service.first_readable_task_id_for_agent(
                agent_id=self.agent_id
            )
            if task_id is None:
                continue
            try:
                task_message = await self.get_next_task_message_by_task_id(
                    task_id=task_id, timeout=remaining
                )
            except AgentTaskNotFoundError:
                # The muxer selected this task itself. Deletion between selection and
                # read is a benign lifecycle race, so advance to the next record.
                continue
            if task_message is END_OF_STREAM:
                # Earliest outbox exhausted and released; advance to the next one. A
                # shut down, drained outbox returns END_OF_STREAM immediately, so this is
                # instantaneous and the loop stays bounded by the number of outboxes;
                # the budget is enforced by the reads above.
                continue
            # A message, or `None` if the budget elapsed with nothing produced.
            return task_message

    def _first_outbox_with_pending_message(self) -> str | None:
        # Scan tracked outboxes in insertion order and return the task ID of the first
        # one with a message waiting, or None if none do. Insertion order gives a stable,
        # fair-enough policy that favours the earliest tasked capabilities. Outboxes that
        # have reached end of stream (a finished capability, fully drained) are dropped as
        # we pass them so they do not accumulate. `empty()` and the end of stream check
        # are plain reads (no outbox lock), so this is a cheap best-effort probe: an
        # outbox reported as ready may be raced empty by another reader before we pull
        # from it, which the caller handles.
        ended_task_ids: list[str] = []
        found_task_id: str | None = None
        for task_id, outbox in self._task_runtime_service.readable_outboxes_for_agent(
            agent_id=self.agent_id
        ):
            if not outbox.empty():
                found_task_id = task_id
                break
            if outbox.is_at_end_of_stream():
                ended_task_ids.append(task_id)
        for task_id in ended_task_ids:
            self._task_runtime_service.release_outbox(task_id=task_id)
        return found_task_id

    async def get_next_task_message_any(
        self, timeout: float | None = None
    ) -> TaskLaunchMessageModel | TaskInputMessageModel | None:
        """Get the first available task message from any tasked outbox.

        Waits across every tracked outbox at once and returns the first available
        message, interleaving (muxing) messages in the order they are produced. A
        capability that streams messages and then exits still has its buffered tail
        drained here, since reads follow the outbox lifecycle, not the capability's.
        `timeout` is the total budget until the next message and spans both waiting for a
        capability to start and waiting for one to produce a message; None waits
        indefinitely and 0 polls without blocking. If every outbox drains to end of
        stream while waiting, it keeps blocking until a new task starts."""
        loop = asyncio.get_running_loop()
        deadline = None if timeout is None else loop.time() + timeout

        # Outer loop: repeats only if the outbox we picked was raced empty (or drained to
        # end of stream) between scanning and pulling, in which case we wait again.
        while True:
            task_id: str | None = None

            # Wait for any outbox to have a message. The shared _outbox_activity
            # condition is notified on every successful outbox put, so a wake means some
            # outbox may now be readable. A finished outbox with no buffered messages
            # produces no notify and is skipped (and pruned) by the scan, so once every
            # outbox has drained to end of stream we block here until a newly started
            # task produces its first message.
            async with self._outbox_activity:
                while True:
                    task_id = self._first_outbox_with_pending_message()
                    if task_id is not None:
                        break
                    remaining = None if deadline is None else deadline - loop.time()
                    if remaining is not None and remaining <= 0:
                        return None
                    try:
                        await asyncio.wait_for(self._outbox_activity.wait(), remaining)
                    except TimeoutError:
                        return None

            # The activity lock is released before reading so it is never held while
            # touching an outbox. The outbox likewise notifies the activity condition
            # only after releasing its own lock, so the two locks are never held at the
            # same time by anyone and no lock ordering cycle can form. A non-blocking
            # read cannot deadlock here regardless.
            try:
                task_message = await self.get_next_task_message_by_task_id(
                    task_id=task_id, timeout=0
                )
            except AgentTaskNotFoundError:
                # The muxer selected this task itself, so disappearance here is a
                # lifecycle race rather than invalid caller input.
                continue
            if task_message is not None and task_message is not END_OF_STREAM:
                return task_message
            # `None` (the message was taken by another reader) or END_OF_STREAM (the
            # outbox drained to end of stream) between the scan and the read. Loop and
            # wait for the next one.

    async def drain_task_messages_by_task_id(
        self, task_id: str | uuid.UUID
    ) -> AsyncGenerator[TaskLaunchMessageModel | TaskInputMessageModel]:
        """Infinitely loop and drain task messages from a task until it completes"""
        while True:
            task_message = await self.get_next_task_message_by_task_id(
                task_id=task_id, timeout=None
            )
            # With timeout=None the read only ever returns a message or END_OF_STREAM
            # (never a `None` timeout), so end of stream is the sole terminating signal.
            if task_message is END_OF_STREAM:
                break
            yield task_message

    async def drain_task_messages_sequential(
        self,
    ) -> AsyncGenerator[TaskLaunchMessageModel | TaskInputMessageModel]:
        """Infinitely loop and drain task messages from the earliest running agent
        capability until it completes, then drain the next one and so on."""
        while True:
            task_message = await self.get_next_task_message_sequential(timeout=None)
            if task_message is None:
                continue
            yield task_message

    async def drain_task_messages_any(
        self,
    ) -> AsyncGenerator[TaskLaunchMessageModel | TaskInputMessageModel]:
        """Infinitely loop and drain task messages from any running agent in the order
        of their availability"""
        while True:
            task_message = await self.get_next_task_message_any(timeout=None)
            if task_message is None:
                continue
            yield task_message

    async def dispatch_task_output_message(
        self, task_output_message: TaskOutputMessageModel
    ) -> bool:
        task_id = str(task_output_message.task_id)

        # Results can legitimately arrive late: the task may have completed, timed out or
        # been deleted between being tasked and the agent posting its result. These are
        # benign lifecycle races, not caller errors, so we drop the stale result and log
        # it rather than raising and pushing the burden of an unrecoverable condition
        # onto the caller and ultimately the remote agent.
        try:
            task = await self.get_task_by_task_id(task_id=task_output_message.task_id)
        except AgentTaskNotFoundError:
            self.logger.warning(
                "Agent {} received a task output message for task '{}' that does not "
                "exist (it may have been deleted). The message was dropped.",
                self,
                task_id,
            )
            return False

        if task.state != TaskState.RUNNING:
            self.logger.warning(
                "Agent {} received a task output message for task {} with status {} "
                "that is not running. The message was dropped.",
                self,
                task,
                task.status_text,
            )
            return False

        # A running task should always have a live runtime with an attached inbox. If it
        # does not, the capability finished or was torn down concurrently, so drop and
        # log rather than dereferencing a missing entry out of the dispatch path.
        runtime = self._task_runtime_service.get_task_runtime(task_id=task.task_id)
        if runtime is None or runtime.inbox is None:
            self.logger.warning(
                "Agent {} received a task output message for a running task {} but no "
                "inbox is tracked for it. The message was dropped.",
                self,
                task,
            )
            return False

        try:
            await runtime.inbox.put(task_message=task_output_message)
            return True
        except asyncio.QueueShutDown:
            self.logger.warning(
                "Agent {} received a task output message for a running task {} but its "
                "capabilities inbox was marked as shutting down. The message was "
                "dropped.",
                self,
                task,
            )
            return False

    async def get_all_tasks(
        self,
        state: TaskState | None = None,
    ) -> list[Task]:
        return await self._tasks_service.get_all_tasks(
            agent_id=self.agent_id,
            status=state,
        )

    async def get_all_queued_tasks(self) -> list[Task]:
        return await self.get_all_tasks(state=TaskState.QUEUED)

    async def get_all_running_tasks(self) -> list[Task]:
        return await self.get_all_tasks(state=TaskState.RUNNING)

    async def get_all_succeeded_tasks(self) -> list[Task]:
        return await self.get_all_tasks(state=TaskState.SUCCEEDED)

    async def get_all_failed_tasks(self) -> list[Task]:
        return await self.get_all_tasks(state=TaskState.FAILED)

    async def get_all_errored_tasks(self) -> list[Task]:
        return await self.get_all_tasks(state=TaskState.ERRORED)

    async def get_task_by_task_id(
        self,
        task_id: str | uuid.UUID,
        state: TaskState | None = None,
    ) -> Task:
        task = await self._tasks_service.find_task(
            task_id=task_id,
            agent_id=self.agent_id,
            status=state,
        )
        if task is None:
            raise AgentTaskNotFoundError(task_id=normalize_uuid(value=task_id))
        return task

    async def get_queued_task_by_task_id(self, task_id: str | uuid.UUID) -> Task:
        return await self.get_task_by_task_id(task_id=task_id, state=TaskState.QUEUED)

    async def get_running_task_by_task_id(self, task_id: str | uuid.UUID) -> Task:
        return await self.get_task_by_task_id(task_id=task_id, state=TaskState.RUNNING)

    async def get_succeeded_task_by_task_id(self, task_id: str | uuid.UUID) -> Task:
        return await self.get_task_by_task_id(
            task_id=task_id, state=TaskState.SUCCEEDED
        )

    async def get_failed_task_by_task_id(self, task_id: str | uuid.UUID) -> Task:
        return await self.get_task_by_task_id(task_id=task_id, state=TaskState.FAILED)

    async def get_errored_task_by_task_id(self, task_id: str | uuid.UUID) -> Task:
        return await self.get_task_by_task_id(task_id=task_id, state=TaskState.ERRORED)

    async def delete_task_by_task_id(self, task_id: str | uuid.UUID) -> None:
        if (
            await self._tasks_service.find_task(
                task_id=task_id,
                agent_id=self.agent_id,
            )
            is None
        ):
            raise AgentTaskNotFoundError(task_id=str(task_id))
        try:
            # Only a vanished record is translated. TaskNotDeletableError propagates as
            # itself: the task provably belongs to this agent, having just resolved
            # through the agent scoped lookup above, so reporting it as not found would
            # describe a running task as a missing one.
            await self._tasks_service.delete_task_by_task_id(task_id=task_id)
        except TaskNotFoundError:
            raise AgentTaskNotFoundError(task_id=str(task_id)) from None

    async def error_pending_tasks(self, error_message: str) -> list[Task]:
        return await self._tasks_service._error_pending_tasks_for_agent(
            agent=self,
            error_message=error_message,
        )

    def mark_as_active(self) -> None:
        self._status = AgentStatus.ACTIVE

    def mark_as_inactive(self) -> None:
        self._status = AgentStatus.INACTIVE

    def to_json(self) -> dict[str, JsonValue]:
        return {
            "agent_id": str(self.agent_id),
            "name": self.name,
            "description": self.description,
            "endpoint": self.endpoint,
            "agent_type": self.agent_type,
            "capabilities": {
                name: capability.to_json()
                for name, capability in self._agent_handler.capabilities.items()
            },
            "user": self.user,
            "is_admin": self.is_admin,
            "os": self.os,
            "version": self.version,
            "arch": self.arch,
            "pid": self.pid,
            "locale": self.locale,
            "remote_ip": self.remote_ip,
            "local_ip": self.local_ip,
            "hostname": self.hostname,
            "datetime_first_checked_in": self.datetime_first_checked_in.isoformat(),
            "datetime_last_checked_in": self.datetime_last_checked_in.isoformat(),
            "status": self.status,
            "connected_listener": self.connected_listener.to_json_reference()
            if self.connected_listener is not None
            else None,
            "agent_data": copy.deepcopy(self.agent_data),
        }

    def to_json_reference(self) -> dict[str, JsonValue]:
        return {
            "agent_id": str(self.agent_id),
            "name": self.name,
            "agent_type": self.agent_type,
        }

    async def _serialize_completed_task(
        self,
        completed_task: Task,
    ) -> dict[str, JsonValue]:
        if completed_task.total_count <= 0:
            return completed_task.to_json()
        try:
            page = await self._tasks_service.read_event_log_page(
                task_id=completed_task.task_id
            )
            return completed_task.to_json(event_log_page=page)
        except TaskNotFoundError, TasksDatabaseError:
            # If the task was deleted immediately after completion or the page read
            # failed, still emit the authoritative completed snapshot.
            return completed_task.to_json()

    async def _save_completion(
        self,
        task_id: uuid.UUID,
        save: Callable[[], Awaitable[TaskCompletionResult | None]],
        retry_delays: Iterable[float],
    ) -> TaskCompletionResult | None:
        for delay in retry_delays:
            try:
                return await save()
            except TasksDatabaseError as exc:
                self.logger.error(
                    "Failed to save the outcome of task {}, retrying in {}s: {}",
                    task_id,
                    delay,
                    exc,
                )
            await asyncio.sleep(delay)
        return await save()

    async def _start_agent_capability(
        self,
        agent_capability: type[BaseAgentCapability],
        task: Task,
    ) -> None:
        task_logger = logger.bind(
            logger_name=f"Agent Task - {task}",
            logger_type=LoggerType.AGENT_TASK_LOGGER,
        )
        task_event_logger = self._tasks_service.create_event_logger_for_task(
            task_id=task.task_id,
            system_logger=task_logger,
        )

        async def _agent_capability_task_handler(
            agent_capability: BaseAgentCapability,
            task: Task,
        ):
            # Strip redundant information from the task to create the initial task
            # message
            task_launch_message = TaskLaunchMessageModel(
                task_id=task.task_id,
                command=task.command,
                arguments=task.arguments,
            )
            final_state: TaskState
            error_record: TaskErrorRecord | None = None
            event_type: EventLogEntryType | None = None
            entry_message: str | None = None
            entry_data: dict[str, JsonValue] | None = None
            queued_warning: str | None = None
            fatal_exception_outcome = False

            try:
                task_outcome = await agent_capability.execute(
                    task_launch_message=task_launch_message
                )

                # execute() returning after a cancellation was requested means the
                # capability caught its own CancelledError instead of letting it
                # propagate. Teardown cancels the handler before it errors the task
                # or destroys the record, so resuming here would drive a terminal
                # transition, and fire AGENT_TASK_COMPLETED, for a task that is
                # already terminal or already deleted. Re-assert the cancellation
                # the capability suppressed: cancelling() is non-zero from the
                # moment cancel() is called, whether or not the exception survived
                # the capability body.
                handler_async_task = asyncio.current_task()
                if handler_async_task is not None and handler_async_task.cancelling():
                    # Named rather than silently re-raised: the framework recovers, but
                    # a capability that suppresses cancellation is an extension bug and
                    # recovering quietly would leave it undiagnosable.
                    self.logger.warning(
                        "Agent {} had capability '{}' suppress the cancellation of "
                        "task {} and return normally. The framework re-asserted the "
                        "cancellation, but capabilities must let CancelledError "
                        "propagate rather than catching it and returning.",
                        self,
                        agent_capability.name,
                        task.task_id,
                    )
                    raise asyncio.CancelledError

                # Upon returning without raising an error classify `task_outcome` so a
                # single atomic `complete_task` transaction writes state, error,
                # completion timestamp, and any terminal event log entry together.
                if isinstance(task_outcome, Success):
                    final_state = TaskState.SUCCEEDED
                    event_type = EventLogEntryType.SUCCESS
                    entry_message = task_outcome.message
                    entry_data = task_outcome.data
                    queued_warning = (
                        "Agent {} completed task {} to SUCCESS but the task never "
                        "left QUEUED, its launch message was never popped so it was "
                        "never acknowledged by the agent nor transitioned through "
                        "RUNNING."
                    )
                elif isinstance(task_outcome, Failure):
                    # Failure is the standard deliberate failure path, returned by
                    # on_execute to report a task failure to the operator.
                    final_state = TaskState.FAILED
                    error_record = TaskErrorRecord.from_framework_error(
                        error=AgentCapabilityExecutionError(
                            agent_capability_name=agent_capability.name,
                            error_message=task_outcome.message,
                            detail=task_outcome.data,
                        )
                    )
                    event_type = EventLogEntryType.FAILURE
                    entry_message = task_outcome.message
                    entry_data = task_outcome.data
                elif task_outcome is None:
                    # None = the capability used the log-only events pattern and
                    # completed normally without opting in to an explicit outcome.
                    final_state = TaskState.SUCCEEDED
                    queued_warning = (
                        "Agent {} completed task {} normally but the task never left "
                        "QUEUED, its launch message was never popped so it was never "
                        "acknowledged by the agent nor transitioned through RUNNING."
                    )
                else:
                    # Treated as the None case: the capability returned, so it completed,
                    # and an unrecognised return value is not grounds to report a failure
                    # that never happened.
                    self.logger.warning(
                        "Agent {} had a task {} that completed but returned a value "
                        "that was `{!r}` instead of `Success`, `Failure` or `None`. The "
                        "return value was ignored and the task was completed normally, "
                        "but this should be fixed.",
                        self,
                        task,
                        task_outcome,
                    )
                    final_state = TaskState.SUCCEEDED
            except AgentCapabilityLaunchSignalError as exc:
                final_state = TaskState.ERRORED
                error_record = TaskErrorRecord.from_framework_error(
                    error=AgentCapabilityLaunchError(
                        agent_capability_name=agent_capability.name,
                        error_message=exc.message,
                        detail=exc.detail,
                    )
                )
                event_type = EventLogEntryType.FAILURE
                entry_message = exc.message
                entry_data = {"detail": exc.detail}
            except AgentCapabilityExecutionSignalError as exc:
                final_state = TaskState.ERRORED
                error_record = TaskErrorRecord.from_framework_error(
                    error=AgentCapabilityExecutionError(
                        agent_capability_name=agent_capability.name,
                        error_message=exc.message,
                        detail=exc.detail,
                    )
                )
                event_type = EventLogEntryType.FAILURE
                entry_message = exc.message
                entry_data = {"detail": exc.detail}
            except AgentCapabilityFatalError as exc:
                self.logger.error(
                    "Agent {} had capability '{}' fail fatally on task {}. {}",
                    self,
                    agent_capability.name,
                    task.task_id,
                    str(exc),
                )
                fatal_exception_outcome = True
                final_state = TaskState.ERRORED
                error_record = TaskErrorRecord.from_framework_error(error=exc)
                event_type = EventLogEntryType.ERROR
                entry_message = str(exc)
                entry_data = exc.detail
            # No catch-all: execute() classifies everything within the capability contract
            # (launch, dispatch, execution) and the deliberate paths are handled above, so
            # anything left is a bug in this handler. Catching it here could only disguise
            # it as a capability failure, so it propagates to the handler's done callback.

            # Upon returning from the task's execution method the capability is no
            # longer running, so release its inbox (no more results will be routed to
            # it). The outbox remains in the registry so any buffered output can still
            # be drained.
            self._task_runtime_service.release_inbox(task_id=task.task_id)

            completion = await self._save_completion(
                task_id=task.task_id,
                save=lambda: self._tasks_service._complete_task(
                    task_id=task.task_id,
                    state=final_state,
                    error=error_record,
                    event_type=event_type,
                    entry_message=entry_message,
                    entry_data=entry_data,
                ),
                retry_delays=_COMPLETION_RETRY_DELAYS,
            )
            if completion is None:
                # 0 rows affected: the task was deleted or already transitioned to a
                # terminal state (e.g. by agent teardown). Do not emit
                # AGENT_TASK_COMPLETED.
                if fatal_exception_outcome:
                    self.logger.error(
                        "Agent {} could not transition task {} to ERRORED while "
                        "handling a fatal capability exception; it was already "
                        "terminal or deleted.",
                        self,
                        task,
                    )
                return

            # Release the handler from TaskRuntime immediately after completion commits
            # so a concurrent task delete (now legal on the terminal row) cannot cancel
            # this coroutine before it finishes emitting AGENT_TASK_COMPLETED.
            self._task_runtime_service.release_handler(task_id=str(task.task_id))

            if (
                queued_warning is not None
                and completion.previous_state == TaskState.QUEUED
            ):
                self.logger.warning(queued_warning, self, completion.task)

            if event_type is not None and entry_message is not None:
                task_logger.log(
                    EventLogger._LOGURU_LEVELS[event_type],
                    entry_message,
                )

            task_json = await self._serialize_completed_task(
                completed_task=completion.task
            )
            await self._events_service.trigger_event(
                event_type=EventType.AGENT_TASK_COMPLETED,
                message=(
                    f"Agent {self} completed task {completion.task} with status "
                    f"{completion.task.status_text}"
                ),
                data={
                    "agent_id": str(self.agent_id),
                    "task": task_json,
                },
            )

        # Nothing awaits this handler, so this callback is the only place a failure in it
        # can be reported. Calling `exception()` is also what marks the exception as
        # retrieved: without it asyncio reports it as "Task exception was never retrieved"
        # at an arbitrary later point during garbage collection. Mirrors the same handling
        # applied to fire and forget background tasks in `_log_background_task_error`.
        def _on_agent_capability_task_done(handler: asyncio.Task) -> None:
            # Also runs on cancellation after agent or record teardown, so a missing
            # registry entry is a normal outcome.
            self._task_runtime_service.release_handler(task_id=str(task.task_id))

            # Cancellation is the normal teardown path, and asking a cancelled task for its
            # exception re-raises that cancellation, so this has to come first.
            if handler.cancelled():
                return
            escaped_exception = handler.exception()
            if escaped_exception is None:
                return

            # An exception reaching here escaped the handler itself, which is a framework
            # defect: execute() classifies everything within the capability contract and
            # the handler reports all of those outcomes. It also means the handler skipped
            # its own epilogue, so the inbox, the task's terminal state and its completion
            # event are all left to this callback.
            # Avoid logging raw exception chains (including ExceptionGroups) when a
            # database error is anywhere in the chain so underlying SQLAlchemy
            # StatementError bound parameters never leak into server logs.
            if _contains_database_error(escaped_exception):
                self.logger.critical(
                    "A database exception escaped the task handler for agent {} "
                    "capability '{}' on task {}. {}: {}",
                    self,
                    agent_capability.name,
                    task.task_id,
                    type(escaped_exception).__name__,
                    escaped_exception,
                )
            else:
                self.logger.opt(exception=escaped_exception).critical(
                    "An unexpected exception escaped the task handler for agent {} "
                    "capability '{}' on task {}. {}: {}",
                    self,
                    agent_capability.name,
                    task.task_id,
                    type(escaped_exception).__name__,
                    escaped_exception,
                )
            self._task_runtime_service.release_inbox(task_id=task.task_id)

            task_handler_error = AgentCapabilityTaskHandlerError(
                agent_capability_name=agent_capability.name,
                underlying_exception=escaped_exception,
            )

            # Done-callbacks stay synchronous and schedule one background helper that
            # completes the task row in SQL and emits AGENT_TASK_COMPLETED.
            async def _complete_and_emit_handler_error() -> None:
                completion = await self._save_completion(
                    task_id=task.task_id,
                    save=lambda: self._tasks_service._complete_task(
                        task_id=task.task_id,
                        state=TaskState.ERRORED,
                        error=TaskErrorRecord.from_framework_error(
                            error=task_handler_error
                        ),
                        event_type=EventLogEntryType.ERROR,
                        entry_message=str(task_handler_error),
                        entry_data=task_handler_error.detail,
                    ),
                    retry_delays=itertools.chain(
                        _COMPLETION_RETRY_DELAYS,
                        itertools.repeat(_COMPLETION_FALLBACK_RETRY_DELAY),
                    ),
                )

                # 0 rows affected means the task was deleted or already terminal:
                # do not emit AGENT_TASK_COMPLETED.
                if completion is None:
                    return

                task_logger.log(
                    EventLogger._LOGURU_LEVELS[EventLogEntryType.ERROR],
                    str(task_handler_error),
                )
                task_json = await self._serialize_completed_task(
                    completed_task=completion.task
                )
                await self._events_service.trigger_event(
                    event_type=EventType.AGENT_TASK_COMPLETED,
                    message=(
                        f"Agent {self} completed task {completion.task} with status "
                        f"{completion.task.status_text}"
                    ),
                    data={
                        "agent_id": str(self.agent_id),
                        "task": task_json,
                    },
                )

            run_async_background_task(coroutine=_complete_and_emit_handler_error())

        # Capabilities run with the services of this agent's handler, plus the task's
        # system logger and SQL-backed event logger. Imported here: the server services
        # import this module.
        from consortium.server.server_services import AgentCapabilityServices

        try:
            running_agent_capability = construct_bound(
                cls=agent_capability,
                bind=lambda capability: {
                    "_services": AgentCapabilityServices.for_agent_capability(
                        services=self._agent_handler.services, agent=self
                    ),
                    "_task_logger": task_logger,
                    "_event_logger": task_event_logger,
                },
                arguments={"agent": self, "task": task},
            )
        except Exception as exc:
            # Construction failed after the QUEUED row was inserted: record the failure
            # honestly as ERRORED so no orphan QUEUED row is left behind, then re-raise.
            construction_error = AgentCapabilityFatalError(
                agent_capability_name=agent_capability.name,
                phase=AgentCapabilityPhase.LAUNCH,
                underlying_exception=exc,
            )
            try:
                await self._tasks_service._complete_task(
                    task_id=task.task_id,
                    state=TaskState.ERRORED,
                    error=TaskErrorRecord.from_framework_error(
                        error=construction_error
                    ),
                    event_type=EventLogEntryType.ERROR,
                    entry_message=str(construction_error),
                    entry_data=construction_error.detail,
                )
            except TasksDatabaseError as db_exc:
                self.logger.error(
                    "Failed to mark task {} as ERRORED after capability construction "
                    "failure: {}",
                    task.task_id,
                    db_exc,
                )
            raise

        agent_capability_task = asyncio.create_task(
            _agent_capability_task_handler(
                agent_capability=running_agent_capability,
                task=task,
            ),
        )
        runtime = TaskRuntime()
        runtime.attach(
            handler=agent_capability_task,
            inbox=running_agent_capability._task_messages_inbox,
            outbox=running_agent_capability._task_messages_outbox,
        )
        self._task_runtime_service.attach_task_runtime(
            task_id=task.task_id,
            agent_id=self.agent_id,
            task_runtime=runtime,
        )

        agent_capability_task.add_done_callback(_on_agent_capability_task_done)
