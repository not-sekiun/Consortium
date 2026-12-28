# REST Client (`RestAPI`)

`RestAPI` authenticates with `/api/login`, manages the `aiohttp.ClientSession` and Bearer
token, and validates every response against the Pydantic wire models in
`consortium.api.models`. Pass passwords as plain strings. The client masks the one it logs
in with, so its `repr()` never shows it.

Use `RestAPI` as an async context manager to automatically log in on entry and disconnect
(log out and close the underlying HTTP session) on exit, even if an error is raised inside
the block:

```python
import asyncio

from consortium.api.rest import RestAPI


async def main() -> None:
    async with RestAPI(
        username="admin",
        password="admin",
        remote_host="127.0.0.1",
        remote_port=9999,
    ) as rest_api:
        release = await rest_api.get_server_release()
        print(f"Connected to Consortium {release.version} ({release.codename})")

        agents = await rest_api.get_all_agents()
        for agent in agents:
            print(agent.agent_id, agent.name, agent.status)


if __name__ == "__main__":
    asyncio.run(main())
```

The client does not escape the text it returns, such as the name of an agent. Handle it as
your program needs before you show it: see
[Text is returned unescaped](../server-api-overview.md#text-is-returned-unescaped).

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

If an exception is raised inside the `async with` block and disconnecting also fails, the
original exception is preserved with the disconnect failure attached as a note.

If you need to manage the lifecycle manually across a longer-lived object, call
`await rest_api.connect()` and `await rest_api.disconnect()` explicitly. `disconnect()`
logs the session out on the server when it can, and always discards the local session, so
it is safe to call when the server is unreachable or the client never logged in.

For a server that uses HTTPS, see
[Connecting over TLS](python-client-overview.md#connecting-over-tls).
