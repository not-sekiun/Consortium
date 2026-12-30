# Event Types

`EventType` is a `StrEnum` defined in `consortium/api/models/enums.py` and re-exported
from `consortium.framework.event_hooks`. Each value is a string identifier for a specific
framework occurrence. Use these values in the `event_types` class attribute of a
`BaseEventHook` subclass to declare which events the hook subscribes to.

Because `EventType` is a `StrEnum`, its values compare equal to their string
representations. A set literal of strings like `{"AGENT_REGISTERED", "SERVER_STOPPING"}`
works anywhere a `set[EventType]` is expected.

`event_types` is the declaration and nothing more: it is read off the class when the
hook is validated and loaded. To see or change what a hook is subscribed to while it is
running, use `subscribed_event_types`, `subscribe_to_event_type()` and
`unsubscribe_from_event_type()`.

## Server events

| EventType         | Fires when                                                                                                        |
|-------------------|-------------------------------------------------------------------------------------------------------------------|
| `SERVER_STARTED`  | The server has started and is accepting connections. A handler that raises is logged and does not stop the server |
| `SERVER_STOPPING` | The server has received a shutdown signal and is beginning to stop                                                |

## Listener events

| EventType                  | Fires when                                                  |
|----------------------------|-------------------------------------------------------------|
| `LISTENER_CREATED`         | A new listener instance is created from a listener template |
| `LISTENER_UPDATED`         | A listener's properties are modified                        |
| `LISTENER_DELETED`         | A listener is deleted                                       |
| `LISTENER_STARTED`         | A listener transitions to the RUNNING state                 |
| `LISTENER_STOPPED`         | A listener transitions to the STOPPED state                 |
| `LISTENER_CANCELLED`       | A listener's run is cancelled                               |
| `LISTENER_COMPLETED`       | A listener's `on_running()` returns without a stop          |
| `LISTENER_RUNTIME_ERRORED` | A listener raises a `ListenerRuntimeError` during execution |
| `LISTENER_FATAL`           | A listener's run ends with an unhandled exception           |

## Agent generator events

| EventType                         | Fires when                                                 |
|-----------------------------------|------------------------------------------------------------|
| `AGENT_GENERATOR_CREATED`         | A new agent generator is created from an agent template    |
| `AGENT_GENERATOR_UPDATED`         | An agent generator's properties are modified               |
| `AGENT_GENERATOR_DELETED`         | An agent generator is deleted                              |
| `AGENT_GENERATOR_STARTED`         | An agent generator transitions to the RUNNING state        |
| `AGENT_GENERATOR_STOPPED`         | An agent generator transitions to the STOPPED state        |
| `AGENT_GENERATOR_CANCELLED`       | An agent generator's run is cancelled                      |
| `AGENT_GENERATOR_COMPLETED`       | An agent generator finishes its build steps                |
| `AGENT_GENERATOR_RUNTIME_ERRORED` | An agent generator raises a runtime error during execution |
| `AGENT_GENERATOR_FATAL`           | An agent generator's run ends with an unhandled exception  |

## Agent events

| EventType            | Fires when                                                                                                                                  |
|----------------------|---------------------------------------------------------------------------------------------------------------------------------------------|
| `AGENT_REGISTERED`   | An agent successfully checks in and is registered in the framework                                                                          |
| `AGENT_CHECKED_IN`   | A registered agent submits a check-in (heartbeat or status update)                                                                          |
| `AGENT_UPDATED`      | An agent's properties are modified                                                                                                          |
| `AGENT_DEREGISTERED` | An agent is removed from the framework registry                                                                                             |
| `AGENT_DELETED`      | An agent is deleted from the framework registry                                                                                             |
| `AGENT_TASKED`       | A task is dispatched to an agent                                                                                                            |
| `TASK_COMPLETED`     | An agent task finishes and reaches a terminal state (whether from an agent result submission or server-side/errored completion without one) |
| `TASK_DELETED`       | A retained task record is deleted                                                                                                           |

## Channel events

Each event carries the channel metadata returned by `GET /api/ws/channels/{channel_id}`.

| EventType          | Fires when                                                |
|--------------------|-----------------------------------------------------------|
| `CHANNEL_OPENED`   | A channel is opened (for example, when a task starts)     |
| `CHANNEL_DISPOSED` | A channel is disposed (for example, when its task finishes or is deleted) |

## User events

| EventType         | Fires when                                             |
|-------------------|--------------------------------------------------------|
| `USER_LOGGED_IN`  | A user successfully authenticates and begins a session |
| `USER_UPDATED`    | A session's display name, username, role or permissions change |
| `USER_LOGGED_OUT` | A user's session ends                                  |

## Resource events

Payload, asset, and artifact events all follow the same CRUD pattern.

| EventType          | Fires when                            |
|--------------------|---------------------------------------|
| `PAYLOAD_CREATED`  | A new payload is created and stored   |
| `PAYLOAD_UPDATED`  | A payload's properties are modified   |
| `PAYLOAD_DELETED`  | A payload is deleted                  |
| `ASSET_CREATED`    | A new asset is created and stored     |
| `ASSET_UPDATED`    | An asset's properties are modified    |
| `ASSET_DELETED`    | An asset is deleted                   |
| `ARTIFACT_CREATED` | A new artifact is created and stored  |
| `ARTIFACT_UPDATED` | An artifact's properties are modified |
| `ARTIFACT_DELETED` | An artifact is deleted                |

## Credential events

Each event for a single credential carries the metadata returned by
`GET /api/credentials/{credential_id}`: never the secret, its hash or its length. Read those
with `self.services.credentials.get_secret()`.

| EventType                   | Fires when                                                                 |
|-----------------------------|----------------------------------------------------------------------------|
| `CREDENTIAL_CREATED`        | A new credential is stored                                                 |
| `CREDENTIAL_UPDATED`        | A credential's properties are modified, or a repeated harvest merges into it |
| `CREDENTIAL_DELETED`        | A credential is deleted                                                    |
| `CREDENTIALS_BULK_INGESTED` | A batch of credentials is stored. Carries only the counts, and replaces the events for each credential |

## Stage events

| EventType       | Fires when                                                       |
|-----------------|------------------------------------------------------------------|
| `STAGE_CREATED` | A hosted stage is created                                        |
| `STAGE_UPDATED` | A hosted stage's configuration or download count is updated      |
| `STAGE_DELETED` | A hosted stage is deleted                                        |
| `STAGE_SERVED`  | A hosted stage is acquired for delivery to a listener or caller  |

## Encryption events

The event data describes the key or profile. It holds public keys and certificates, never
secret key material.

| EventType                    | Fires when                                                    |
|------------------------------|---------------------------------------------------------------|
| `ENCRYPTION_KEY_CREATED`     | An encryption key or certificate is created or imported       |
| `ENCRYPTION_KEY_UPDATED`     | An encryption key's name, description or metadata is modified |
| `ENCRYPTION_KEY_DELETED`     | An encryption key is deleted                                  |
| `ENCRYPTION_PROFILE_CREATED` | A new encryption profile is created                           |
| `ENCRYPTION_PROFILE_UPDATED` | An encryption profile's properties are modified               |
| `ENCRYPTION_PROFILE_DELETED` | An encryption profile is deleted                              |

## Usage examples

Subscribe to a single event:

```python
from consortium.framework.event_hooks import BaseEventHook, EventType


class EventHook(BaseEventHook):
    event_types = {EventType.AGENT_REGISTERED}
```

Subscribe to all agent lifecycle events:

```python
event_types = {
    EventType.AGENT_REGISTERED,
    EventType.AGENT_CHECKED_IN,
    EventType.AGENT_UPDATED,
    EventType.AGENT_DEREGISTERED,
    EventType.AGENT_TASKED,
    EventType.TASK_COMPLETED,
}
```

Subscribe to server lifecycle events only:

```python
event_types = {EventType.SERVER_STARTED, EventType.SERVER_STOPPING}
```

Subscribe to all resource creation events:

```python
event_types = {
    EventType.PAYLOAD_CREATED,
    EventType.ASSET_CREATED,
    EventType.ARTIFACT_CREATED,
}
```

Dynamic subscription from a config file (as used by `webhook_sender`):

```python
async def on_setup(self) -> None:
    for event_name in self.environment.config["events"]:
        if event_name in EventType:
            self.subscribe_to_event_type(event_name)
        else:
            self.logger.warning("'{}' is not a valid EventType.", event_name)
```

`subscribe_to_event_type()` works at any point in the hook's lifecycle, including from
`on_triggered()`. Subscribing to an event type the hook already handles is a no-op, and
an event name that is not a valid `EventType` raises `InvalidEventTypeError`, which is
why the example filters first rather than letting it raise.
