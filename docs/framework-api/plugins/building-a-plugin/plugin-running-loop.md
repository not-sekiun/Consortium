# Plugin Running Loop

`on_running()` is the plugin's main loop. The framework wraps it in an asyncio Task
immediately after `on_started()` returns. This Task runs concurrently with all other
server activity.

!!! warning
    **`on_running()` must never block the event loop.** Calling `time.sleep()`, performing
    synchronous network I/O, or any CPU-heavy loop without an `await` will stall the entire
    server for the duration of that call. Every wait must yield control back to the event
    loop with `await`.

## The stop_event pattern

`self.stop_event` is an `asyncio.Event` that the framework sets when `stop()` is called.
For a periodic loop, wait on the stop event with a timeout rather than using
`asyncio.sleep()`. This allows the plugin to respond immediately to a stop request
instead of sleeping through a full interval:

```python
async def on_running(self) -> None:
    while True:
        agents = self.services.agents_service.get_all_agents()
        self.logger.info(self._build_report(agents))
        self.environment.total_reports_emitted += 1

        try:
            await asyncio.wait_for(
                self.stop_event.wait(),
                timeout=self.environment.interval,
            )
            # stop_event was set: a stop was requested, exit the loop cleanly
            break
        except asyncio.TimeoutError:
            # The interval elapsed normally, continue to the next iteration
            pass
```

Contrast this with `asyncio.sleep()`, which would keep the plugin unresponsive to stop
requests for the full interval duration. The `stop_event.wait()` with timeout pattern is
the idiomatic choice for any periodic plugin.

For plugins that do not need a timer and simply need to stay alive until stopped, the
minimal form is:

```python
async def on_running(self) -> None:
    await self.stop_event.wait()
```

## Using the server

`self.server` is the [server API](../../../reference/framework/server-api-reference.md):
the stable interface every extension uses to reach the server. It is grouped by area,
and every method is typed and documented, so your editor completes and explains it:

```python
listeners = self.server.listeners.get_all()
generators = self.server.agent_generators.get_all()
templates = self.server.listeners.get_all_templates()
```

Operations that change a listener's state are async. For example, to start a listener
you have selected:

```python
await self.server.listeners.start(listener.listener_id)
```

Subscribe to events in `on_setup()` and unsubscribe in `on_teardown()`:

```python
from consortium.framework.services import EventType

async def on_setup(self) -> None:
    self.server.events.subscribe(EventType.STOP_SERVER, self._save)

async def on_teardown(self) -> None:
    self.server.events.unsubscribe(EventType.STOP_SERVER, self._save)
```

Catch errors from
[`consortium.framework.services.errors`](../../../reference/framework/server-api-reference.md#errors),
for example `NotFoundError` when an ID no longer exists. Never import from
`consortium.server`: those are the server's internals and can change in any release.

!!! note "`self.services`"
    `self.services` exposes the server's raw internal services. It still works for
    anything the server API does not cover yet, but it is not a stable API: names and
    signatures change without notice. The debug console plugin
    (`consortium/extensions/plugins/debug_console/`) gives you live, tab-completed
    access to it at runtime.

Continue to [Plugin Shutdown](plugin-shutdown.md) to handle the end of the loop.
