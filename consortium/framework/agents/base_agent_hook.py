from enum import StrEnum
from typing import TYPE_CHECKING, get_type_hints

from pydantic import BaseModel, ValidationError

from consortium.framework._core.extensions import ExtensionServicesMixin
from consortium.framework._core.utils import (
    resolve_extension_filepath,
    resolve_validation_error_parameter,
)
from consortium.framework.framework_exceptions.agent_hooks_framework_exceptions import (
    EmptyAgentHookExecutionTriggersError,
    EmptyAgentHookNameError,
    InvalidAgentHookConfigurationParameterTypeError,
    MissingAgentHookConfigurationParameterError,
)

if TYPE_CHECKING:
    from loguru import Logger

    from consortium.framework.objects.agent_objects import AgentProtocol


class AgentLifecycleEvent(StrEnum):
    """Agent lifecycle events that can trigger automatic hook execution.

    Used in `BaseAgentHook.execution_triggers` to declare which lifecycle phases
    invoke the hook.
    """

    ON_REGISTERED = "ON_REGISTERED"
    ON_CHECKED_IN = "ON_CHECKED_IN"
    ON_DEREGISTERED = "ON_DEREGISTERED"
    ON_DELETED = "ON_DELETED"


class _BaseAgentHookModel(BaseModel):
    name: str
    description: str
    execution_triggers: set[AgentLifecycleEvent]


class BaseAgentHook(ExtensionServicesMixin):
    """Base class for handler-scoped hooks that run on agent lifecycle events.

    Hooks are declared in an ordered list on a `BaseAgentHandler` (`hooks = [...]`).
    They receive the live `agent` and the handler's `services` namespace, and interact
    with agents through `self.services` (for example by submitting a task via
    `self.services.agents.task`).

    Execution and error semantics:

    - `ON_REGISTERED`, `ON_DEREGISTERED`, and `ON_DELETED` hooks are awaited inline in
      declared order under a per-hook time limit.
    - Hook failures are **fail-open**: unexpected exceptions, timeouts, and
      self-cancellation are logged and isolated so remaining hooks still run and the
      lifecycle transition completes. To deliberately reject an agent during
      `ON_REGISTERED`, raise `AgentRegistrationDeniedError` (exported from
      `consortium.framework.agents` and `consortium.framework.signal_exceptions`);
      registration is rolled back, any tasks queued by earlier hooks are stopped, and
      no `AGENT_REGISTERED` event is emitted.
    - Because `ON_REGISTERED` hooks run before `AGENT_REGISTERED` is emitted, a task
      submitted by an `ON_REGISTERED` hook emits `AGENT_TASKED` before
      `AGENT_REGISTERED` (or without `AGENT_REGISTERED` if a later hook denies
      registration).
    - `ON_CHECKED_IN` hooks run in the background so check-ins do not block listener
      polling. At most one `ON_CHECKED_IN` hook run executes at a time per agent
      (additional check-ins while a run is in flight are skipped), and any in-flight
      check-in run is cancelled when the agent is deregistered or deleted.

    Attributes:
        name: Unique identifier for this hook within its agent handler. Required and
            must be non-empty.
        description: Human-readable explanation of what this hook does.
        execution_triggers: Non-empty set of `AgentLifecycleEvent` values that trigger
            this hook. Normalized to a `frozenset` at class definition time.
        agent: The live agent instance for this hook invocation.
        services: Server services namespace from the owning `BaseAgentHandler`.
    """

    name: str
    description: str = ""
    execution_triggers: set[AgentLifecycleEvent] | frozenset[AgentLifecycleEvent]

    def __init__(self, agent: AgentProtocol) -> None:
        self.agent = agent

    def __init_subclass__(cls, **kwargs):
        filepath = resolve_extension_filepath(cls)
        for required_attr in ("name", "execution_triggers"):
            if not hasattr(cls, required_attr):
                raise MissingAgentHookConfigurationParameterError(
                    agent_hook_filepath=filepath,
                    parameter_name=required_attr,
                )

        try:
            validated = _BaseAgentHookModel(
                name=cls.name,
                description=cls.description,
                execution_triggers=cls.execution_triggers,
            )
        except ValidationError as exc:
            parameter_name, parameter_type = resolve_validation_error_parameter(
                exc=exc,
                parameter_types=get_type_hints(_BaseAgentHookModel),
            )
            raise InvalidAgentHookConfigurationParameterTypeError(
                agent_hook_str=filepath,
                parameter_name=parameter_name,
                parameter_type=parameter_type,
            ) from None

        if not validated.name:
            raise EmptyAgentHookNameError(agent_hook_filepath=filepath)
        if not validated.execution_triggers:
            raise EmptyAgentHookExecutionTriggersError(agent_hook_str=validated.name)

        cls.execution_triggers = frozenset(validated.execution_triggers)
        super().__init_subclass__(**kwargs)

    def __str__(self) -> str:
        return self.name

    def __repr__(self) -> str:
        return (
            f"AgentHook("
            f"name={self.name!r}, "
            f"description={self.description!r}, "
            f"execution_triggers={self.execution_triggers!r}"
            f")"
        )

    @property
    def logger(self) -> Logger:
        """System logger bound to this hook invocation and its agent."""
        bound_logger = getattr(self, "_hook_logger", None)
        if bound_logger is None:
            raise RuntimeError(
                f"{type(self).__name__}.logger was accessed before a logger was bound "
                "to this hook."
            )
        return bound_logger

    async def on_execute(self, event: AgentLifecycleEvent) -> None:
        """Execute hook logic when one of `execution_triggers` fires.

        Args:
            event: The specific `AgentLifecycleEvent` that triggered this execution.
        """
        ...
