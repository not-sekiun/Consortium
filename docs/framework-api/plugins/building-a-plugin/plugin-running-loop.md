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

During a normal [shutdown](plugin-shutdown.md), the framework sets `self.stop_event`
after `on_stopped()` succeeds. If the hook refuses the stop, the event stays unset
and the loop continues. A periodic loop can wait on this `asyncio.Event` with a
timeout so it can exit as soon as the event is set.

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

## Accessing services

`self.services` (`ExtensionServicesProtocol`) holds the
[shared extension services](../../../reference/services/services-overview.md). The getters
below are synchronous.

```python
agents = self.services.agents_service.get_all_agents()
listeners = self.services.listeners_service.get_all_listeners()
generators = self.services.agent_generators_service.get_all_agent_generators()
```

Other operations, including lifecycle changes and event dispatch, are async. Follow each method's signature in the
[service reference](../../../reference/services/listeners-service-reference.md)
and await async methods. For example, to start a listener you have selected:

```python
await self.services.listeners_service.start_listener_by_listener_id(
    listener_id=listener.listener_id,
)
```

Continue to [Plugin Shutdown](plugin-shutdown.md) to handle the end of the loop.
