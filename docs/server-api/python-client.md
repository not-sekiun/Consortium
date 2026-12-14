# Python Client (`consortium.api`)

If you are automating Consortium from Python, you do not need to construct raw HTTP or
WebSocket frames by hand. The `consortium.api` package provides the same typed async REST
and Events WebSocket clients—and shared Pydantic wire models—used internally by both the
interactive client and the agentic harness.

`consortium.api` has no dependency on `consortium.server`, `consortium.framework`, or
`consortium.client`; it only depends on `aiohttp`, `websockets`, `pydantic`, and `loguru`.

## Package structure

| Module                      | Contents                                                                                      |
|-----------------------------|-----------------------------------------------------------------------------------------------|
| `consortium.api.rest`       | `RestAPI`: typed async client for the `/api` REST endpoints.                                  |
| `consortium.api.events`     | `WebsocketsEventsAPI` and `EventHandler`: typed async client for `/api/ws/events`.            |
| `consortium.api.models`     | Shared Pydantic wire models (`AgentModel`, `ListenerModel`, `TaskModel`, `UserAccountModel`, `EventMessageModel`, etc.) and enums (`EventType`, `State`, `OptionType`, `UserPermissions`, `TaskState`, `AgentStatus`, `EventLogEntryType`). |
| `consortium.api.exceptions` | Typed exception hierarchy rooted at `ConsortiumAPIError`.                                     |

## Using `RestAPI`

`RestAPI` authenticates with `/api/login`, manages the `aiohttp.ClientSession` and Bearer
token, and validates every response against the Pydantic wire models in
`consortium.api.models`. Passwords are accepted as Pydantic `SecretStr` values so they are
never exposed in `repr()`.

```python
import asyncio

from pydantic import SecretStr

from consortium.api.rest import RestAPI


async def main() -> None:
    rest_api = RestAPI(
        username="admin",
        password=SecretStr("admin"),
        remote_host="127.0.0.1",
        remote_port=9999,
    )
    await rest_api.connect()
    try:
        release = await rest_api.get_server_release()
        print(f"Connected to Consortium {release.version} ({release.codename})")

        agents = await rest_api.get_all_agents()
        for agent in agents:
            print(agent.agent_id, agent.name, agent.status)
    finally:
        await rest_api.disconnect()


if __name__ == "__main__":
    asyncio.run(main())
```

Most `RestAPI` methods return the matching wire model (for example `ReleaseModel`,
`list[AgentModel]`, `ListenerModel`, `TaskModel`, `UserAccountModel`, `RoleModel`,
`AssetModel`, `ArtifactModel`, `PayloadModel`). There are two exceptions:

- **Delete and action methods** that have no response payload (for example
  `delete_asset_by_resource_id`, `delete_artifact_by_resource_id`,
  `delete_payload_by_resource_id`) return `None`.
- **Download methods** (`download_asset_by_resource_id`,
  `download_artifact_by_resource_id`, `download_payload_by_resource_id`) are synchronous
  methods that return an `AsyncGenerator[bytes]` streaming chunks from the server rather
  than buffering the whole file in memory:

```python
with open("downloaded.bin", "wb") as output_file:
    async for chunk in rest_api.download_artifact_by_resource_id(
        resource_id=artifact_id,
        maximum_chunk_size=65536,
    ):
        output_file.write(chunk)
```

Calling `disconnect()` logs out and closes the underlying HTTP session; call `close()`
if you only want to tear down the local HTTP session without issuing a logout request.

## Using `WebsocketsEventsAPI`

`WebsocketsEventsAPI` wraps `/api/ws/events`. Its `connect(rest_api)` method takes a
connected `RestAPI` instance and automatically mints a fresh single-use ticket from
`POST /api/ws/ticket` for each handshake, so tickets are never reused across reconnects.

Event handlers are async functions accepting a validated `EventMessageModel`:

```python
import asyncio

from pydantic import SecretStr

from consortium.api.events import WebsocketsEventsAPI
from consortium.api.models.enums import EventType
from consortium.api.models.event_models import EventMessageModel
from consortium.api.rest import RestAPI


async def on_agent_registered(event: EventMessageModel) -> None:
    print(f"[{event.event_type}] {event.message} -> {event.data}")


async def main() -> None:
    rest_api = RestAPI(
        username="admin",
        password=SecretStr("admin"),
        remote_host="127.0.0.1",
        remote_port=9999,
    )
    events_api = WebsocketsEventsAPI(remote_host="127.0.0.1", remote_port=9999)

    await rest_api.connect()
    try:
        await events_api.connect(rest_api=rest_api)
        await events_api.start()
        try:
            await events_api.subscribe_to_event(
                event_type=EventType.AGENT_REGISTERED,
                event_handler=on_agent_registered,
            )
            await events_api.wait_for_failure()
        finally:
            await events_api.disconnect()
    finally:
        await rest_api.disconnect()


if __name__ == "__main__":
    asyncio.run(main())
```

## Error handling

All errors raised by `RestAPI` and `WebsocketsEventsAPI` inherit from
`ConsortiumAPIError` in `consortium.api.exceptions`:

- **REST errors (`RestAPIError`):**
  - `RestAPIAuthenticationError` (`InvalidRestAPICredentialsError`,
    `RestAPIAlreadyLoggedInError`, `RestAPINotLoggedInError`)
  - `RestAPIConnectionError` (transport failure or timeout)
  - `RestAPIOperationError` (structured HTTP error response carrying `.status_code`,
    `.code`, `.message`, and `.detail`)
  - `RestAPIProtocolError` / `InvalidServerRestAPILoginResponseError` (response failed wire
    model validation or did not match the server protocol)
- **WebSocket errors (`WebsocketsAPIError`):**
  - `WebsocketsAPIConnectionError` (`WebsocketsAPIFailedToObtainTicketError`,
    `WebsocketsAPITicketRejectedError`, `WebsocketsAPIFailedToConnectError`,
    `WebsocketsAPIReceiverError`, `WebsocketsAPIAlreadyConnectedError`,
    `WebsocketsAPINotConnectedError`)
  - `ServerWebsocketsAPIErrorResponseError` and `InvalidServerWebsocketAPIResponseError`
  - Subscription and handler lifecycle errors (`InvalidEventTypeError`,
    `EventHandlerNotSubscribedError`, `EventTypeNotSubscribedError`,
    `WebsocketsAPIHandlerAlreadyRunningError`, `WebsocketsAPIHandlerNotRunningError`)
