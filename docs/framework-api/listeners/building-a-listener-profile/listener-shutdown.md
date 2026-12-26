# Listener Shutdown

During [a normal stop](../../runnable-lifecycle.md#stopping-and-cancelling),
`on_stopped()` releases the listener's resources. Raise `ListenerStopError`
before closing anything if the listener must keep running. Waiting for
`stop_event` inside this hook would deadlock the stop.

```python
    async def on_stopped(self) -> None:
        if hasattr(self.environment, "server"):
            self.environment.server.close()
            self.logger.info("TCP JSON Listener stopped.")
```

Do not await `wait_closed()` on an asyncio server here. It waits for every open connection to
end, and an agent that stays connected would keep the listener from stopping.

A listener that runs uvicorn has to check that its port is free first, as the bundled HTTP
listener does: uvicorn calls `sys.exit()` on a busy port, which stops the Consortium server.

## on_cancelled

`on_cancelled()` runs when the listener is cancelled rather than stopped normally. It
should release the same resources as `on_stopped()`, but it may run before `on_running()`
finished initialising, so guard attribute access with `hasattr`:

```python
    async def on_cancelled(self) -> None:
        # stop() may have been called before on_running() stored the server
        if hasattr(self.environment, "server"):
            self.environment.server.close()
```

That guard is the practical reason runtime state lives on `self.environment` rather than
directly on `self`: a cancellation mid-startup can reach the shutdown hooks before the
server object exists, and the `hasattr` check keeps that case simple.

Continue to [Listener Error Handling](listener-error-handling.md) for runtime and fatal
errors.
