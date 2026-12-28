# Runnable Lifecycle

Listeners, plugins and agent generators share the same lifecycle for each run.
Read `self.status.state` to see the current state. A plugin can run several times
between registration and teardown. See [Loading and shutting down extensions](framework-api-overview.md#how-the-server-loads-and-shuts-down-extensions)
for when `on_setup()` and `on_teardown()` run.

## State transitions

The diagram follows one run. A refused start returns to `INITIALIZED`. A refused
stop returns to `RUNNING`.

```mermaid
stateDiagram-v2
    [*] --> INITIALIZED
    INITIALIZED --> STARTED : start()
    STARTED --> INITIALIZED : start refused or cancelled
    STARTED --> RUNNING : on_started() succeeded
    RUNNING --> COMPLETED : on_running() returned normally
    RUNNING --> STOPPING : stop()
    STOPPING --> RUNNING : stop refused or cancelled
    STOPPING --> STOPPED : on_stopped() succeeded
    RUNNING --> CANCELLED : run cancelled
    RUNNING --> ERRORED : runtime error signalled
    RUNNING --> FATAL : unhandled exception
    STARTED --> FATAL : unhandled exception
    STOPPING --> FATAL : unhandled exception
```

A run that fails while it is being stopped, or in `on_completed()`, ends in `ERRORED` or
`FATAL` too.

After a run ends in `COMPLETED`, `STOPPED`, `CANCELLED`, `ERRORED` or `FATAL`,
`reset()` returns it to `INITIALIZED`. You can also start another run directly.

## Starting a run

`start()` clears `stop_event`, enters `STARTED` and awaits `on_started()`.
If that hook succeeds, the framework schedules a task that enters `RUNNING` and
awaits `on_running()`. Keep the event loop responsive while this task runs.

A start that an operator asks for is cancelled, and reported as an error, after 30
seconds. The runnable then returns to `INITIALIZED`. Shutting the server down or forcing
an unload cancels a start that hangs too.

If `on_running()` returns while the state is still `RUNNING`, the framework enters
`COMPLETED` and calls `on_completed()`. Returning as part of a stop skips this hook.

## Stopping and cancelling

| Operation | What happens |
|---|---|
| Normal stop | `stop()` enters `STOPPING` and awaits `on_stopped()`. On success it sets `stop_event` and enters `STOPPED`. The running task may still be finishing. |
| Refused stop | If `on_stopped()` signals a refusal, or its caller cancels the stop while the hook is pending, the state returns to `RUNNING` and `stop_event` stays unset. A stop that an operator asks for is cancelled, and reported as an error, after 30 seconds by default (see [Extension time limits](../server-usage/server-configuration.md#extension-time-limits)). |
| Cancel the run | `cancel()` cancels the running task. When cancellation succeeds, the framework enters `CANCELLED` and calls `on_cancelled()`. A stopped run whose task is still finishing can be cancelled too: it stays `STOPPED` and no hook is called. An operator's cancel waits up to 30 seconds by default for the run to end, then reports an error. The run enters `CANCELLED` if it ends later. |

!!! warning "Avoid a deadlock"
    Never wait inside `on_stopped()` for `stop_event` or for work that needs it.
    The framework waits for the hook to return before setting the event.

## Errors

Only two states carry an error in `self.status.error`.

| State | Error | Hook |
|---|---|---|
| `ERRORED` | `RunnableRuntimeError` for a signalled runtime failure | `on_errored(error)` |
| `FATAL` | `RunnableFatalError` for an unhandled exception | `on_fatal(exc, phase)` |

An exception in a completion, cancellation or error handler can also lead to
`FATAL`. So does awaiting a task that was cancelled without catching its
`asyncio.CancelledError`, unless the runnable itself is being cancelled. See [Framework exceptions](../reference/framework/framework-overview.md#exceptions)
for how signals raised inside hooks relate to errors seen by callers.

### Restarting after an error

Restart from a separate task. It waits for the failed run to end. A hook that runs as part
of a start, stop or cancel cannot call `start()`, `stop()` or `cancel()` on its own
runnable: the call raises a `RuntimeError`.

```python
async def on_fatal(self, exc: Exception, phase: RunnableLifeCyclePhase) -> None:
    await super().on_fatal(exc, phase)
    if phase is RunnableLifeCyclePhase.RUNNING:
        self._restart_task = asyncio.create_task(self.start())
```

## Guides by type

- [Plugins](plugins/plugins-overview.md#how-plugins-run) cover registration and automatic startup.
- [Listeners](listeners/listeners-overview.md#listener-lifecycle) cover the resources held during a run.
- [Agent generators](agents/building-an-agent-profile/agent-generator.md#generator-lifecycle-hooks) describe how the lifecycle applies to build steps.
