# Plugin Shutdown

Use `on_stopped()` to flush buffers or save the plugin's state. The framework
awaits this hook before setting `stop_event`, so waiting for the event here would
deadlock the stop. See [Stopping and cancelling](../../runnable-lifecycle.md#stopping-and-cancelling)
for the order of callbacks and what happens if the stop is refused.

```python
async def on_stopped(self) -> None:
    self.logger.info(
        "Agent Report Plugin stopped after {} report(s) emitted.",
        self.environment.total_reports_emitted,
    )
```

Raise `PluginStopError` to refuse the stop. The framework restores `RUNNING` and
leaves `stop_event` unset, so check whether stopping is possible before releasing
resources the plugin needs to keep running:

```python
async def on_stopped(self) -> None:
    try:
        self._flush_pending_data()
    except IOError as exc:
        raise PluginStopError(
            message=f"Failed to flush data on stop: {exc}",
        ) from exc
```

Keep `on_stopped()` short. An unload, and the server's shutdown, wait for a plugin to
stop for a timeout: by default 30 seconds on unload and 10 seconds at shutdown (see
[Extension time limits](../../../server-usage/server-configuration.md#extension-time-limits)).
If `on_stopped()` is still running then, the stop is cancelled (`asyncio.CancelledError` is raised in it) and the plugin is `RUNNING`
again, as after a refusal. A plain unload is then refused; a forced unload, and shutdown,
cancel the plugin instead (`on_cancelled()` runs) before tearing it down. The same
happens to a plugin that refuses to stop.

The same timeout covers what `on_running()` still does after `stop_event` is set, and
`on_teardown()` does not run until `on_running()` has returned. If it is still running when
the timeout ends, a plain unload is refused and the plugin stays loaded but `STOPPED`. A
forced unload, and shutdown, cancel `on_running()`, without calling `on_cancelled()`.

## on_completed

`on_completed()` fires when `on_running()` returns normally while the plugin is still
in `RUNNING`. For example, `auto_updater` finishes after a single check and inherits
the default no-op `on_completed()`. A loop that exits because `stop_event` was set
skips this hook.

For a plugin whose loop is guarded by `stop_event`, leave `on_completed()` as a no-op:

```python
async def on_completed(self) -> None:
    pass
```

Continue to [Plugin Error Handling](plugin-error-handling.md) to handle runtime and
fatal
errors.
