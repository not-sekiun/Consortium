# Agent hooks

An agent hook runs for agents owned by one [handler](agent-handler.md). For example,
it can log when an agent registers or leaves. [Event hooks](../../event-hooks/event-hooks-overview.md)
are a separate extension type that subscribes to server events.

For how agent hooks and capabilities implement session-level staging (and how that
differs from transport-level staging in a listener), see [Staging](../staging.md).

## Declare a hook

Subclass `BaseAgentHook` and give it a non-empty `name`, an optional `description` and
a non-empty set of `AgentLifecycleEvent` values in `execution_triggers`. The server
calls `async def on_execute(self, event)` with the event that triggered the hook.

Inside `on_execute`, `self.agent` is the live agent, `self.services` gives you the
handler's server services and `self.logger` records messages with the hook and agent
already identified.

An `ON_REGISTERED` hook can also deny the registration, by raising
`AgentRegistrationDeniedError` imported from `consortium.framework.agents`. This is the
exception hook authors raise; the one the listener receives is a separate class of the
same name. See [Registration failures and rollback](#registration-failures-and-rollback).

This handler logs registrations and removals.

```python
from consortium.framework.agents import (
    AgentLifecycleEvent,
    BaseAgentHandler,
    BaseAgentHook,
)


class LogLifecycle(BaseAgentHook):
    name = "log_lifecycle"
    description = "Record registrations and removals in the system log."
    execution_triggers = {
        AgentLifecycleEvent.ON_REGISTERED,
        AgentLifecycleEvent.ON_DEREGISTERED,
        AgentLifecycleEvent.ON_DELETED,
    }

    async def on_execute(self, event: AgentLifecycleEvent) -> None:
        self.logger.info("Lifecycle event: {}", event.value)


class AgentHandler(BaseAgentHandler):
    label = "example.handlers.audit"
    name = "Audit Handler"
    description = "Log changes in agent registration."
    version = "0.1.0"
    compatible_framework_version = ">=0.1.0a1"
    authors = {"Your Name"}
    agent_type = "audit"
    hooks = [LogLifecycle]
```

List the hook classes in `hooks` in the order they should run. The framework rejects
a set here because order matters. Hook names must be unique within the handler.

## When hooks run

The server runs matching hooks in list order. Registration, deregistration and deletion
each wait for their hooks to finish.

| Event | What the hook can expect |
|---|---|
| `ON_REGISTERED` | The agent exists, but the listener is still waiting for registration to finish. Keep these hooks quick. |
| `ON_CHECKED_IN` | The hooks run in the background. Each agent can have one run at a time. Check-ins still count during a run, but the server skips their hooks without queuing a later run. |
| `ON_DEREGISTERED` | The server has already deregistered the agent. You can read `self.agent` but cannot task it. |
| `ON_DELETED` | The server has already deleted the agent. As with deregistration, you cannot task it. |

Removing an agent cancels its running check-in hooks. If an `ON_CHECKED_IN` hook or a
capability deregisters or deletes its own agent, the server cancels the caller too.
Code after the removal call does not run. The server still completes removal, runs the
matching hooks and emits `AGENT_DEREGISTERED` or `AGENT_DELETED`.

## Registration failures and rollback

Each hook has its own [time limit](../../../server-usage/server-configuration.md#extension-time-limits)
of 10 seconds by default. If a hook times out, cancels itself or raises an unexpected
exception, the server logs the failure and continues with the next hook. Registration
still succeeds unless a hook explicitly denies it or the agent is removed.

An `ON_REGISTERED` hook signals denial by raising `AgentRegistrationDeniedError` from
`consortium.framework.agents`. The server skips the remaining hooks, removes the agent,
cancels any check-in run and stops unfinished tasks queued by earlier hooks. It never
emits `AGENT_REGISTERED` for that registration.

```python
from consortium.framework.agents import (
    AgentLifecycleEvent,
    AgentRegistrationDeniedError,
    BaseAgentHook,
)


class RequireLinux(BaseAgentHook):
    name = "require_linux"
    description = "Reject agents that do not report a Linux host."
    execution_triggers = {AgentLifecycleEvent.ON_REGISTERED}

    async def on_execute(self, event: AgentLifecycleEvent) -> None:
        if self.agent.os != "linux":
            raise AgentRegistrationDeniedError(f"Unsupported OS: {self.agent.os!r}.")
```

The listener receives a different exception with the same name,
`consortium.framework.object_exceptions.AgentRegistrationDeniedError`, with the hook's
name and reason in the message. For a [remote listener](../../../server-api/remote-providers-api/running-listeners.md),
`RegisterAgent` returns `FAILED_PRECONDITION`.

A task submitted during registration is already waiting when the agent first asks for
work. Its `AGENT_TASKED` event precedes `AGENT_REGISTERED`. If a later hook denies
registration, observers can see `AGENT_TASKED` without a corresponding `AGENT_REGISTERED`.
