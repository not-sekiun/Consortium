# Event Logger Hook

Appends framework events to a newline-delimited JSON (JSONL) file for offline inspection
and analysis.

| Property           | Value |
|--------------------|-------|
| Label              | `event_logger_hook` |
| Extension path     | `event_hooks/event_logger_hook` |
| Enabled by default | No |

## Behavior

During `on_setup`, the hook loads `config.json` from its root directory and validates it
with Pydantic. A missing, malformed, or schema-invalid config fails setup so the hook does
not load silently misconfigured (see [Failure behavior](#failure-behavior)). It then narrows
its subscriptions to `event_types` (the class statically declares every `EventType`, so a
configured subset unsubscribes from the rest), creates parent directories for the output
path, and starts a background writer task.

During `on_triggered`, each event is serialized with `event.to_json()`, stamped with a UTC
timestamp, and placed on an in-memory queue. Event dispatch never performs blocking disk
I/O directly. Each record is written as one JSON line:

```json
{"event_type": "AGENT_REGISTERED", "message": "Agent registered", "data": {}, "timestamp": "2026-08-20T09:15:04.512383+00:00"}
```

| Field        | Source |
|--------------|--------|
| `event_type` | `Event.event_type` as a string |
| `message`    | `Event.message` |
| `data`       | `Event.data`, verbatim |
| `timestamp`  | UTC ISO 8601 timestamp recorded when the event is enqueued |

The writer task takes a record from the queue, drains any records already queued behind it,
and appends the batch in a single write on a worker thread. Because one task owns all file
writes, JSON lines are never interleaved.

During `on_teardown`, a stop sentinel is enqueued and the writer task is awaited so all
queued records are flushed before the hook unloads.

## Configuration

`config.json` is committed in the extension directory because it holds no credentials:

```json
{
    "output_file": "events.jsonl",
    "event_types": null,
    "queue_max_size": null
}
```

| Field            | Default  | Description                                                                                                                                                                 |
|------------------|----------|-----------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| `output_file`    | Required | Destination JSONL path. Relative paths resolve against the hook's root directory. Missing parent directories are created automatically, and existing files are appended to. |
| `event_types`    | `null`   | `null` records all event types. Provide a list of `EventType` names (such as `TASK_COMPLETED`, `LISTENER_STARTED`, `PAYLOAD_CREATED`) to filter recorded events.            |
| `queue_max_size` | `null`   | `null` leaves the in-memory queue unbounded. Set a positive integer to bound memory usage; `on_triggered` then waits when the writer falls behind.                          |

Configuration is loaded once during setup. Restart the server or reload the hook after
editing `config.json`.

## Enabling and usage

The hook ships disabled because it writes every received event to disk. Enable it and
restart the server:

```shell
uv run consortium.py extension enable event_hooks/event_logger_hook
```

Tail the output file while the server runs:

```powershell
Get-Content consortium/extensions/event_hooks/event_logger_hook/events.jsonl -Wait -Tail 10
```

Each line is standalone JSON and can be queried directly with `jq`, Python, or
`pandas.read_json(..., lines=True)`.

## Failure behavior

Configuration errors are fatal at load time; runtime write errors are logged without
interrupting event dispatch:

| Situation | Behavior |
|-----------|----------|
| `config.json` missing | `on_setup` raises `FileNotFoundError`, wrapped as `EventHookSetupError`; subscriptions are rolled back and the hook does not load. |
| `config.json` malformed, invalid, or contains unknown keys | `on_setup` raises `ValueError` with validation details; the hook does not load. |
| Output directory cannot be created | `OSError` propagates from `on_setup` and the hook does not load. |
| Runtime write failure | Logged as an error naming the output file; the failed batch is dropped and the writer continues draining the queue. |
| Queue full (when `queue_max_size` is set) | `on_triggered` waits for capacity, applying backpressure to event dispatch. |
| Process killed without clean shutdown | `on_teardown` does not run and buffered records not yet written are lost. |

## Notes

- Events are dispatched concurrently, so `on_triggered` can be re-entered before an earlier
  call returns. Line order reflects queue insertion completion rather than strict timestamp
  order; sort by `timestamp` when exact ordering matters.
- The output file is not rotated or gitignored. Manage rotation externally and keep log
  files out of version control.
- Event `data` is stored verbatim and may contain operational details about listeners,
  agents, and tasks. Treat the output file as sensitive.
- The hook uses core dependencies only and has no `pyproject.toml`.
