# Survey Every New Agent

When a new agent connects, you often want to collect baseline information right away
that registration does not include (such as the directory it landed in) and keep that
record across server restarts.

In this tutorial you build an event hook that reacts to `AGENT_REGISTERED`, queues a
command on the agent, waits for `TASK_COMPLETED`, reads the task's output, and saves the
result in the extension store.

**Services used:**

- [`agents`](../../reference/services/agents-service-reference.md) to queue a command on
  an agent
- [`tasks`](../../reference/services/tasks-service-reference.md) to read a finished task
  and its event log
- [`extension_database`](../../reference/services/extension-database-service-reference.md)
  to persist JSON records scoped to your extension

This tutorial focuses on the services. For the full event hook lifecycle, see
[Building an Event Hook](../event-hooks/building-an-event-hook/project-setup.md).

## Project layout

Create a new event hook directory under `consortium/extensions/event_hooks/agent_survey/`:

```
consortium/extensions/event_hooks/agent_survey/
├── manifest.json
└── event_hook.py
```

`manifest.json`:

```json
{
  "entry_point": "event_hook:EventHook",
  "enabled": true,
  "type": "event-hook"
}
```

## Step 1: Subscribe to events and load saved state

The hook needs two events: `AGENT_REGISTERED` (to queue the survey) and `TASK_COMPLETED`
(to save the answer). In `on_setup()`, initialize a set to track the task IDs this hook
queued, and read any surveys already stored from earlier runs with
`self.services.extension_database.get_all()`.

```python
class EventHook(BaseEventHook):
    label = "acme.event_hooks.agent_survey"
    name = "Agent Survey"
    description = (
        "Runs a survey command on every newly registered agent "
        "and saves the output to the extension store."
    )
    version = "0.1.0"
    compatible_framework_version = ">=0.1.0a1"
    authors = {"Your Name"}
    event_types = {
        EventType.AGENT_REGISTERED,
        EventType.TASK_COMPLETED,
    }

    SURVEY_COMMAND = "pwd"
    COLLECTION = "surveys"

    async def on_setup(self) -> None:
        self.environment.pending_tasks: set[str] = set()
        existing = await self.services.extension_database.get_all(
            collection=self.COLLECTION,
        )
        self.logger.info(
            "Agent Survey ready ({} saved survey(s)).",
            len(existing),
        )
```

`self.services.extension_database` is automatically namespaced to your extension's
`label`, so collection names like `"surveys"` cannot collide with another extension. All
of its methods are `async`. See [Persisting Extension Data](../persisting-extension-data.md)
for details.

## Step 2: Queue the survey when an agent connects

`AGENT_REGISTERED` carries the serialized agent dictionary (`agent.to_json()`), which
includes `"agent_id"`. Call `await self.services.agents.task(...)` to queue the command:

```python
    async def _on_agent_registered(self, agent_data: dict) -> None:
        agent_id = agent_data["agent_id"]
        try:
            task = await self.services.agents.task(
                agent_id=agent_id,
                command=self.SURVEY_COMMAND,
                arguments={},
            )
        except AgentCapabilityNotFoundError:
            self.logger.info(
                "Skipping survey for {}: '{}' capability is not available.",
                agent_id,
                self.SURVEY_COMMAND,
            )
            return
        except AgentNotFoundError:
            return

        self.environment.pending_tasks.add(str(task.task_id))
        self.logger.info(
            "Queued '{}' survey (task {}) for agent {}.",
            self.SURVEY_COMMAND,
            task.task_id,
            agent_id,
        )
```

Three details matter here:

- **Validate before queueing:** `agents.task()` validates the command and its arguments
  before creating a task. If an agent of another type does not have a `pwd` capability,
  it raises `AgentCapabilityNotFoundError` (from `consortium.framework.object_exceptions`).
  If the capability fails *after* starting, `agents.task()` does not raise: the task runs
  and finishes as `TaskState.ERRORED`.
- **`Task` is an immutable snapshot:** The `Task` returned by `agents.task()` reflects the
  task at creation time (`QUEUED`). It never updates in place; to see its finished state,
  fetch it again from `self.services.tasks`.
- **Track only your own tasks:** `TASK_COMPLETED` fires for every task on the server,
  including tasks operators run by hand. Recording `str(task.task_id)` in
  `pending_tasks` lets the completion handler ignore everything else.

## Step 3: Read the task output and save it

`TASK_COMPLETED` carries `{"agent_id": ..., "task": ...}`. Because `on_triggered()` calls
run concurrently and in no fixed order (see
[Concurrency and re-entrancy](../event-hooks/building-an-event-hook/event-hook-triggering.md)),
check and remove `task_id` from `pending_tasks` before the first `await`:

```python
async def _on_task_completed(self, event_data: dict) -> None:
    task_id = event_data["task"]["task_id"]
    if task_id not in self.environment.pending_tasks:
        return
    self.environment.pending_tasks.discard(task_id)

    try:
        task, log_page = await self.services.tasks.get_with_event_log_page(
            task_id=task_id,
            limit=10,
        )
    except TaskNotFoundError:
        self.logger.warning(
            "Survey task {} was deleted before its output was saved.",
            task_id,
        )
        return

    output = [
        {"message": entry.message, "data": entry.data} for entry in log_page.entries
    ]
    record = {
        "task_id": str(task.task_id),
        "command": task.command,
        "state": str(task.state),
        "output": output,
        "completed_at": (
            task.datetime_completed.isoformat()
            if task.datetime_completed is not None
            else None
        ),
    }
    await self.services.extension_database.put(
        collection=self.COLLECTION,
        key=str(task.agent_id),
        value=record,
    )
```

Notice how task output is fetched:

- A `Task` snapshot holds metadata and a log summary (`total_count`, `current_progress`),
  not the output lines themselves. `self.services.tasks.get_with_event_log_page()` returns
  both the fresh `Task` snapshot and a page of `EventLogEntry` records (ordered oldest
  first).
- An agent can answer with text (`entry.message`), structured data (`entry.data`) or both,
  depending on the capability, so the hook saves both.
- The `TASK_COMPLETED` payload also includes up to 10 recent entries on
  `event_data["task"]["event_log"]`, but reading from `self.services.tasks` gives you
  typed `Task` and `EventLogPage` objects and lets you choose the page size.
- A finished task reaches one of four terminal states: `TaskState.SUCCEEDED`,
  `TaskState.FAILED`, `TaskState.ERRORED`, or `TaskState.CANCELLED`. Saving the state
  alongside the output makes failed surveys visible too.

## Complete code

`consortium/extensions/event_hooks/agent_survey/event_hook.py`:

```python
from consortium.api.models.enums import TaskState
from consortium.framework.event_hooks import BaseEventHook, EventType
from consortium.framework.object_exceptions import AgentCapabilityNotFoundError
from consortium.framework.service_exceptions import (
    AgentNotFoundError,
    TaskNotFoundError,
)


class EventHook(BaseEventHook):
    label = "acme.event_hooks.agent_survey"
    name = "Agent Survey"
    description = (
        "Runs a survey command on every newly registered agent "
        "and saves the output to the extension store."
    )
    version = "0.1.0"
    compatible_framework_version = ">=0.1.0a1"
    authors = {"Your Name"}
    event_types = {
        EventType.AGENT_REGISTERED,
        EventType.TASK_COMPLETED,
    }

    SURVEY_COMMAND = "pwd"
    COLLECTION = "surveys"

    async def on_setup(self) -> None:
        self.environment.pending_tasks: set[str] = set()
        existing = await self.services.extension_database.get_all(
            collection=self.COLLECTION,
        )
        self.logger.info(
            "Agent Survey ready ({} saved survey(s)).",
            len(existing),
        )

    async def on_triggered(self, event) -> None:
        if event.event_type == EventType.AGENT_REGISTERED:
            await self._on_agent_registered(event.data)
        elif event.event_type == EventType.TASK_COMPLETED:
            await self._on_task_completed(event.data)

    async def _on_agent_registered(self, agent_data: dict) -> None:
        agent_id = agent_data["agent_id"]
        try:
            task = await self.services.agents.task(
                agent_id=agent_id,
                command=self.SURVEY_COMMAND,
                arguments={},
            )
        except AgentCapabilityNotFoundError:
            self.logger.info(
                "Skipping survey for {}: '{}' capability is not available.",
                agent_id,
                self.SURVEY_COMMAND,
            )
            return
        except AgentNotFoundError:
            return

        self.environment.pending_tasks.add(str(task.task_id))
        self.logger.info(
            "Queued '{}' survey (task {}) for agent {}.",
            self.SURVEY_COMMAND,
            task.task_id,
            agent_id,
        )

    async def _on_task_completed(self, event_data: dict) -> None:
        task_id = event_data["task"]["task_id"]
        if task_id not in self.environment.pending_tasks:
            return
        self.environment.pending_tasks.discard(task_id)

        try:
            task, log_page = await self.services.tasks.get_with_event_log_page(
                task_id=task_id,
                limit=10,
            )
        except TaskNotFoundError:
            self.logger.warning(
                "Survey task {} was deleted before its output was saved.",
                task_id,
            )
            return

        output = [
            {"message": entry.message, "data": entry.data} for entry in log_page.entries
        ]
        record = {
            "task_id": str(task.task_id),
            "command": task.command,
            "state": str(task.state),
            "output": output,
            "completed_at": (
                task.datetime_completed.isoformat()
                if task.datetime_completed is not None
                else None
            ),
        }
        await self.services.extension_database.put(
            collection=self.COLLECTION,
            key=str(task.agent_id),
            value=record,
        )
        if task.state == TaskState.SUCCEEDED:
            self.logger.success(
                "Saved survey for agent {}: {}",
                task.agent_id,
                output,
            )
        else:
            self.logger.warning(
                "Survey for agent {} ended as {}: {}",
                task.agent_id,
                task.state,
                task.status_text,
            )
```

## Try it out

1. Set `SURVEY_COMMAND` to a capability of your agent that needs no arguments. `"pwd"` works
   with the bundled Eula agents. Agents without it are skipped, with a line in the server
   log.
2. Restart the server. The log should show `Agent Survey ready (0 saved survey(s)).`
3. Connect an agent. The server log shows the hook queueing the command and saving the
   output as soon as the agent replies.
4. Restart the server (with a persistent database). On startup, `Agent Survey ready`
   reports the saved count from the previous session.

## Next steps

- [Set up an operation in one step](set-up-an-operation-in-one-step.md) to orchestrate
  listeners, agent generators, payloads and staging from a plugin.
- [Build a live status page](build-a-live-status-page.md) to expose agents and task
  results over HTTP.
