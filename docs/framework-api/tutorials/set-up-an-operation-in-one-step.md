# Set Up an Operation in One Step

Standing up an operation by hand takes several steps: create a listener, start it, create
an agent generator pointing at that listener, wait for the payload build to finish, and
host the resulting payload as a stage.

In this tutorial you build a one-shot plugin that runs the whole pipeline automatically.
When `on_running()` finishes, the plugin transitions to `COMPLETED` while the listener,
payload and stage stay live on the server.

**Services used:**

- [`listener_templates`](../../reference/services/listener-templates-service-reference.md)
  and [`listeners`](../../reference/services/listeners-service-reference.md) to look up a
  template, create a listener and start it
- [`agent_templates`](../../reference/services/agent-templates-service-reference.md) and
  [`agent_generators`](../../reference/services/agent-generators-service-reference.md) to
  build a matching agent payload
- [`payloads`](../../reference/services/payloads-service-reference.md) to retrieve the
  built payload
- [`staging`](../../reference/services/staging-service-reference.md) to host the payload
  for download
- [`events`](../../reference/services/events-service-reference.md) to wait for the
  generator's build steps to finish

This tutorial focuses on the services. For the full plugin lifecycle, see
[Building a Plugin](../plugins/building-a-plugin/project-setup.md). For how listeners
serve stages, see [Staging](../agents/staging.md).

## Project layout

Create a plugin directory under `consortium/extensions/plugins/operation_setup/`:

```
consortium/extensions/plugins/operation_setup/
├── manifest.json
└── plugin.py
```

`manifest.json`:

```json
{
  "entry_point": "plugin:Plugin",
  "enabled": true,
  "type": "plugin"
}
```

## Step 1: Declare dependencies on the templates

A plugin can depend on listener and agent extensions by their `label` so the loader
guarantees those templates are registered before the plugin starts:

```python
class Plugin(BasePlugin):
    label = "acme.plugins.operation_setup"
    name = "Operation Setup"
    description = (
        "Starts a listener, builds a matching agent payload, "
        "and hosts the payload as a stage."
    )
    version = "0.1.0"
    compatible_framework_version = ">=0.1.0a1"
    authors = {"Your Name"}
    autostart = True
    extension_dependencies = {
        "consortium.listeners.http_consortium",
        "consortium.agents.eula_python",
    }
```

With `autostart = True` the setup runs as the server starts. Replace the template labels and
parameter dictionaries below with the templates you have installed.

## Step 2: Create and start the listener

Look up the listener template by its stable `label`, create the listener synchronously,
and start it with `blocking=True` so it is listening before the next step runs:

```python
        listener_template = self.services.listener_templates.get_by_label(
            label=self.LISTENER_TEMPLATE_LABEL,
        )
        listener = self.services.listeners.create(
            listener_template_id=listener_template.listener_template_id,
            parameters=self.LISTENER_PARAMETERS,
            name="op-alpha-listener",
        )
        await self.services.listeners.start(
            listener_id=listener.listener_id,
            blocking=True,
        )
```

The bundled HTTP listener only serves stages when its `enable_staging` option is on, so
`LISTENER_PARAMETERS` in the complete code sets it.

Notice the sync/async split:

- `listener_templates.get_by_label()` and `listeners.create()` are synchronous.
- `listeners.start()` is `async`. Passing `blocking=True` waits until the listener's
  `on_started()` hook finishes and it enters `RUNNING`. With the default
  `blocking=False`, `start()` returns as soon as startup begins.

## Step 3: Build the payload and wait for completion

Creating and starting an agent generator follows the same pattern, with one important
difference: `agent_generators.start(..., blocking=True)` waits until the generator has
*started*, not until its build steps finish.

To wait for the build to complete without polling, register a temporary handler on
`self.services.events` for the generator's terminal events *before* calling `start()`,
and always deregister it in a `finally` block:

```python
    async def _run_generator(self, agent_generator_id) -> None:
        target_id = str(agent_generator_id)
        finished: asyncio.Future[None] = asyncio.get_running_loop().create_future()

        def on_event(event) -> None:
            if event.data.get("agent_generator_id") != target_id:
                return
            if finished.done():
                return
            if event.event_type == EventType.AGENT_GENERATOR_COMPLETED:
                finished.set_result(None)
            else:
                finished.set_exception(
                    PluginRuntimeError(
                        message=f"Agent generator failed: {event.message}",
                    )
                )

        terminal_events = (
            EventType.AGENT_GENERATOR_COMPLETED,
            EventType.AGENT_GENERATOR_RUNTIME_ERRORED,
            EventType.AGENT_GENERATOR_FATAL,
            EventType.AGENT_GENERATOR_STOPPED,
            EventType.AGENT_GENERATOR_CANCELLED,
        )
        for event_type in terminal_events:
            self.services.events.register_handler(
                event_type=event_type,
                event_handler=on_event,
            )
        try:
            await self.services.agent_generators.start(
                agent_generator_id=agent_generator_id,
                blocking=True,
            )
            await finished
        finally:
            self.services.events.deregister_handler_from_all(
                event_handler=on_event,
            )
```

Using a synchronous `on_event` handler here is safe because it only checks one field and
resolves an `asyncio.Future` without doing any I/O.

## Step 4: Find the payload and host it as a stage

Payloads do not record which generator built them, and someone else may be building the same
agent type right now. Go through that type's payloads, newest first, and take the first one
built from your template with your parameters. Then register a stage with
`self.services.staging.create()`:

```python
payload = next(
    (
        payload
        for payload in self.services.payloads.get_all(
            agent_type=agent_template.agent_type,
            sort="-datetime_created",
        )
        if self._is_own_payload(payload)
    ),
    None,
)
if payload is None:
    raise PluginRuntimeError(
        message=f"Generator '{generator.name}' completed without storing a payload.",
    )

stage = await self.services.staging.create(
    source_type=StageSourceType.PAYLOAD,
    resource_id=payload.resource_id,
    key=self.STAGE_KEY,
    name="op-alpha-stage",
    description="Payload staged by Operation Setup.",
    allowed_listener_ids=[listener.listener_id],
    max_downloads=self.MAX_DOWNLOADS,
)
```

`payload.data` records what the payload was built from, which is all the check needs:

```python
def _is_own_payload(self, payload) -> bool:
    built_with = payload.data["build_parameters"]
    return payload.data["agent_template"]["label"] == self.AGENT_TEMPLATE_LABEL and all(
        built_with[name] == value for name, value in self.GENERATOR_PARAMETERS.items()
    )
```

Passing `allowed_listener_ids=[listener.listener_id]` restricts downloads of this stage
to the listener you just started, and `max_downloads` caps how many times it can be
served before becoming `EXHAUSTED`.

## Complete code

`consortium/extensions/plugins/operation_setup/plugin.py`:

```python
import asyncio

from consortium.api.models.enums import EventType, StageSourceType
from consortium.framework.plugins import BasePlugin
from consortium.framework.signal_exceptions.plugins_signal_exceptions import (
    PluginRuntimeError,
)


class Plugin(BasePlugin):
    label = "acme.plugins.operation_setup"
    name = "Operation Setup"
    description = (
        "Starts a listener, builds a matching agent payload, "
        "and hosts the payload as a stage."
    )
    version = "0.1.0"
    compatible_framework_version = ">=0.1.0a1"
    authors = {"Your Name"}
    autostart = True
    extension_dependencies = {
        "consortium.listeners.http_consortium",
        "consortium.agents.eula_python",
    }

    # Replace these with the labels and parameters of your installed templates.
    LISTENER_TEMPLATE_LABEL = "consortium.listeners.http_consortium"
    AGENT_TEMPLATE_LABEL = "consortium.agents.eula_python"
    LISTENER_PARAMETERS = {
        "local_host": "127.0.0.1",
        "local_port": 8080,
        "enable_staging": True,
    }
    GENERATOR_PARAMETERS = {"remote_host": "127.0.0.1", "remote_port": 8080}
    STAGE_KEY = "op-alpha/agent.py"
    MAX_DOWNLOADS = 5

    async def on_running(self) -> None:
        # 1. Start the listener.
        listener_template = self.services.listener_templates.get_by_label(
            label=self.LISTENER_TEMPLATE_LABEL,
        )
        listener = self.services.listeners.create(
            listener_template_id=listener_template.listener_template_id,
            parameters=self.LISTENER_PARAMETERS,
            name="op-alpha-listener",
        )
        await self.services.listeners.start(
            listener_id=listener.listener_id,
            blocking=True,
        )
        self.logger.info(
            "Started listener '{}' ({}).",
            listener.name,
            listener.listener_id,
        )

        # 2. Build the payload with an agent generator and wait for completion.
        agent_template = self.services.agent_templates.get_by_label(
            label=self.AGENT_TEMPLATE_LABEL,
        )
        generator = self.services.agent_generators.create(
            agent_template_id=agent_template.agent_template_id,
            parameters=self.GENERATOR_PARAMETERS,
            name="op-alpha-generator",
        )
        await self._run_generator(generator.agent_generator_id)

        # 3. Find the payload that this build stored.
        payload = next(
            (
                payload
                for payload in self.services.payloads.get_all(
                    agent_type=agent_template.agent_type,
                    sort="-datetime_created",
                )
                if self._is_own_payload(payload)
            ),
            None,
        )
        if payload is None:
            raise PluginRuntimeError(
                message=f"Generator '{generator.name}' completed without storing a payload.",
            )

        # 4. Host the payload as a stage restricted to our listener.
        stage = await self.services.staging.create(
            source_type=StageSourceType.PAYLOAD,
            resource_id=payload.resource_id,
            key=self.STAGE_KEY,
            name="op-alpha-stage",
            description="Payload staged by Operation Setup.",
            allowed_listener_ids=[listener.listener_id],
            max_downloads=self.MAX_DOWNLOADS,
        )
        self.logger.success(
            "Operation ready: listener '{}' serving payload '{}' at stage key '{}'.",
            listener.name,
            payload.name,
            stage.key,
        )

    def _is_own_payload(self, payload) -> bool:
        built_with = payload.data["build_parameters"]
        return payload.data["agent_template"][
            "label"
        ] == self.AGENT_TEMPLATE_LABEL and all(
            built_with[name] == value
            for name, value in self.GENERATOR_PARAMETERS.items()
        )

    async def _run_generator(self, agent_generator_id) -> None:
        target_id = str(agent_generator_id)
        finished: asyncio.Future[None] = asyncio.get_running_loop().create_future()

        def on_event(event) -> None:
            if event.data.get("agent_generator_id") != target_id:
                return
            if finished.done():
                return
            if event.event_type == EventType.AGENT_GENERATOR_COMPLETED:
                finished.set_result(None)
            else:
                finished.set_exception(
                    PluginRuntimeError(
                        message=f"Agent generator failed: {event.message}",
                    )
                )

        terminal_events = (
            EventType.AGENT_GENERATOR_COMPLETED,
            EventType.AGENT_GENERATOR_RUNTIME_ERRORED,
            EventType.AGENT_GENERATOR_FATAL,
            EventType.AGENT_GENERATOR_STOPPED,
            EventType.AGENT_GENERATOR_CANCELLED,
        )
        for event_type in terminal_events:
            self.services.events.register_handler(
                event_type=event_type,
                event_handler=on_event,
            )
        try:
            await self.services.agent_generators.start(
                agent_generator_id=agent_generator_id,
                blocking=True,
            )
            await finished
        finally:
            self.services.events.deregister_handler_from_all(
                event_handler=on_event,
            )
```

## Try it out

1. Update `LISTENER_TEMPLATE_LABEL`, `AGENT_TEMPLATE_LABEL`, and their parameter
   dictionaries to match a listener template and compatible agent template installed on
   your server.
2. Restart the server. The log ends the setup with `Operation ready`.
3. Check the result in the client: `list` in the listeners interpreter shows
   `op-alpha-listener` running, `payload list` has the new payload, and `stage list` has
   `op-alpha-stage` at the key `op-alpha/agent.py`.
4. Download the payload from the listener. The bundled HTTP listener serves stages under
   `/stage`:

   ```bash
   curl -O http://127.0.0.1:8080/stage/op-alpha/agent.py
   ```

5. Disable the plugin, so that the next server start does not set everything up again. It
   would also fail with a `DuplicateStageKeyError`, because the stage keeps its key:

   ```bash
   uv run consortium.py extension disable plugins/operation_setup
   ```

## After a restart

If the server uses a persistent database, the payload and the stage are still there after a
restart, and the bundled
[persistence plugin](../../built-in-extensions/plugins/persistence.md) brings the listener
back. The listener has a new ID though, and this stage only allows the old one, so it
refuses every download. Allow the new listener in the client:

```text
listeners                                  # move into the listeners interpreter
list --full-id                             # shows the ID of op-alpha-listener
stage list --full-id                       # shows the ID of op-alpha-stage
stage update <stage_id> -l <listener_id>
```

To avoid this step, leave out `allowed_listener_ids`. Any listener with staging turned on can
then serve the payload, also after a restart.

## Next steps

- [Collect files and credentials](collect-files-and-credentials.md) to read assets, save
  artifacts and store harvested credentials from an agent capability.
- [Build a live status page](build-a-live-status-page.md) to serve a web dashboard from a
  plugin.
