# Event Hook Teardown

`on_teardown()` is called once, when the hook is unloaded or the server shuts down. Use
it to flush state to disk, close open connections, or perform any final cleanup.

At shutdown, after every listener, agent generator and plugin has stopped, extensions
are torn down one at a time: never before an extension that depends on them, and
otherwise plugins, then event hooks, then agent profiles, then agent handlers, then
listener profiles, last loaded first. Before each extension is torn down, the server waits
up to 5 seconds for pending background events to finish.

Before a hook's `on_teardown()` runs, whether on unload or at shutdown, the hook is
unsubscribed from every event type (so `subscribed_event_types` is empty inside
`on_teardown()` and no new event reaches it) and its running `on_triggered()` calls are
waited for up to a timeout: by default 30 seconds on unload and 10 seconds at shutdown (see
[Extension time limits](../../../server-usage/server-configuration.md#extension-time-limits)).
On a forced unload or at shutdown, any `on_triggered()` call still running after the timeout is cancelled
(`asyncio.CancelledError` is raised in it) and waited for up to the timeout again, then
`on_teardown()` runs regardless: a handler that ignores cancellation can still be
running during `on_teardown()`. On a normal unload, if any `on_triggered()` call is
still running when the timeout runs out, `on_teardown()` is not called: the unload is
refused with `EventHookTeardownError` and the hook's subscriptions are restored.

```python
import json


async def on_teardown(self) -> None:
    summary_path = self.root_directory / "last_session_summary.json"
    summary = {
        str(event_type): count for event_type, count in self.environment.counts.items()
    }
    with summary_path.open("w") as f:
        json.dump(summary, f, indent=2)
    self.logger.info("Session summary written to '{}'.", summary_path)
```

`self.root_directory` is a `pathlib.Path` pointing to the directory that
contains your event hook's source files. Use it exactly like
`self.root_directory`
in plugins.

## Signalling teardown failures

Raise `EventHookTeardownError` from `on_teardown()` to signal that cleanup failed. On a
normal unload, this refuses the unload: the hook stays loaded, its subscriptions are
restored, and the extensions service surfaces the failure as an `EventHookTeardownError`
(from `consortium.framework.service_exceptions.event_hooks_service_exceptions`)
carrying your `message` and any structured `detail` you provide. On a forced unload, or
at shutdown, the server logs the failure and removes the hook anyway.

```python
from consortium.framework.signal_exceptions.event_hooks_signal_exceptions import (
    EventHookTeardownError,
)


async def on_teardown(self) -> None:
    try:
        summary_path = self.root_directory / "last_session_summary.json"
        with summary_path.open("w") as f:
            json.dump(self.environment.counts, f, indent=2)
    except OSError as exc:
        raise EventHookTeardownError(
            message=f"Failed to write session summary: {exc}",
            detail={"exception_type": type(exc).__name__},
        ) from exc
```

As with `on_setup()` and `on_triggered()`, do not catch and log teardown failures
internally, and do not let a bare exception escape unremarked: raise
`EventHookTeardownError` so the failure is reported with the same structured
`code`/`message`/`detail` shape as every other framework error.

Continue to [Event Hook Conventions](event-hook-conventions.md) for guidance on
structuring event hook code.
