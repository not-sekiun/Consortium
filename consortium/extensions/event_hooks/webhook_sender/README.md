# Webhook Sender Event Hook

Forwards server events to one or more HTTP webhooks. Supports Discord, Slack, and generic
HTTP POST endpoints.

| Property           | Value |
|--------------------|-------|
| Label              | `consortium.event_hooks.webhook_sender` |
| Extension path     | `event_hooks/webhook_sender` |
| Enabled by default | No |

## Behavior

During `on_setup`, the hook loads `config.json` from its root directory, validates it
against a JSON schema, and subscribes to every listed event type. Unknown event names are
logged as warnings and skipped. A missing, malformed, or schema-invalid config is logged as
a failure and leaves the hook loaded but inert (see [Failure behavior](#failure-behavior)).

During `on_triggered`, the event is serialized with `event.to_json()` and sent via HTTP
POST to each configured webhook using a platform-specific payload:

| Platform  | Payload |
|-----------|---------|
| `discord` | `{"embeds": [{"title": "Event: <event_type>", "description": <message>}]}` |
| `slack`   | `{"attachments": [{"title": <event_type>, "text": <message>}]}` |
| `generic` | `{"event_type": ..., "message": ..., "data": ...}` |

Only `generic` webhooks receive the event's `data` field. `discord` and `slack` receive the
event type and message only.

Failed deliveries (connection errors, timeouts, or HTTP statuses other than `200` and
`204`) are retried up to `max_retries` times with `retry_delay_seconds` between attempts (a
value of `0` still performs one attempt). Each failed attempt is logged as a warning;
exhausting retries logs a failure naming the destination.

## Configuration

`config.json` holds webhook credentials and is gitignored. Create it from
`config.example.json` in `consortium/extensions/event_hooks/webhook_sender/`:

```shell
cp config.example.json config.json
```

Edit `config.json`:

```json
{
    "events": [
        "SERVER_STOPPING",
        "SERVER_STARTED",
        "AGENT_REGISTERED"
    ],
    "webhooks": [
        {
            "platform": "discord",
            "url": "https://discord.com/api/webhooks/<id>/<token>"
        },
        {
            "platform": "generic",
            "url": "https://example.internal/consortium-events"
        }
    ],
    "max_retries": 3,
    "retry_delay_seconds": 5
}
```

| Field                 | Default  | Description                                                                                                  |
|-----------------------|----------|--------------------------------------------------------------------------------------------------------------|
| `events`              | Required | List of `EventType` names to subscribe to (such as `TASK_COMPLETED`, `LISTENER_STARTED`, `PAYLOAD_CREATED`). |
| `webhooks`            | Required | List of destination objects, each with `platform` (`discord`, `slack`, or `generic`) and `url`.              |
| `max_retries`         | `3`      | Number of retry attempts after an initial delivery failure.                                                  |
| `retry_delay_seconds` | `5`      | Delay in seconds between retry attempts.                                                                     |

Configuration is read once during setup. Restart the server or reload the hook after
editing `config.json`.

## Enabling and disabling

The hook ships disabled because it needs your webhook URLs before it can forward anything.
Create `config.json`, then enable the hook and restart the server:

```shell
uv run consortium.py extension enable event_hooks/webhook_sender
```

The server's pre-flight dependency syncer automatically installs the dependencies declared
in `consortium/extensions/event_hooks/webhook_sender/pyproject.toml` on startup.

To stop forwarding events, disable it and restart the server:

```shell
uv run consortium.py extension disable event_hooks/webhook_sender
```

## Failure behavior

The hook degrades without interrupting server startup or event dispatch. Nothing raises out
of `on_triggered`:

| Situation | Behavior |
|-----------|----------|
| `config.json` missing, malformed, or schema-invalid | `on_setup` logs a failure and leaves the hook inert. The first event logs a single warning that forwarding is disabled, then stays quiet. |
| `webhooks` is empty (`[]`) | Setup logs one warning; received events are discarded. |
| Unknown event name in `events` | Logs a warning and skips that name; valid names still subscribe. |
| Webhook unreachable, timed out, or non-200/204 response | Retried up to `max_retries`, then logged as a failure and dropped. |
| Unexpected error for one webhook | Logged, while remaining webhooks still receive the event. |

Because misconfiguration does not abort startup, check the hook's event log if expected
notifications stop arriving.

## Notes

- Webhook URLs act as bearer credentials in plaintext. Keep `config.json` out of version
  control and never put live URLs in `config.example.json`.
- Events are dispatched concurrently, so `on_triggered` can be re-entered concurrently. Each
  invocation uses its own `aiohttp.ClientSession` and delivery order is not guaranteed.
- Forwarded messages can include operational infrastructure details from agent and listener
  events. Consider what is sent to third-party services.
