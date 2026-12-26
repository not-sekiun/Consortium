# Consortium MCP Plugin

Exposes Consortium's REST API operations as Model Context Protocol (MCP) tools over
FastMCP's Streamable HTTP transport.

| Property           | Value |
|--------------------|-------|
| Label              | `consortium.plugins.consortium_mcp` |
| Extension path     | `plugins/consortium_mcp` |
| Enabled by default | No |
| Autostart          | Yes |
| HTTP mount         | `/mcp/` (Bearer authentication required) |

## Behavior

During `on_setup`, the plugin mounts an authenticated ASGI application at `/mcp` via
`extension_app_service.mount()`. Once all extensions have loaded and the server's OpenAPI
schema is finalized, its lifespan builds a `FastMCP` server from
`extension_app_service.get_openapi_schema()` and dispatches tool invocations in-process
through `extension_app_service.call_api()`.

### Toolset curation and annotations

- **Excluded routes:** Authentication and binary transfer routes are excluded from the MCP
  toolset: `POST /api/login`, `POST /api/logout`, `POST /api/ws/ticket`,
  `POST /api/assets/upload`, and `GET /api/{assets,artifacts,payloads}/download/{resource_id}`.
  Administrative logout endpoints remain available.
- **Tool names:** Generated tool names use `snake_case` and stay within 56 characters.
  Longer `operationId` values (`create_listener_through_listener_template_by_listener_template_id`
  and `create_agent_generator_through_agent_template_by_agent_template_id`) are mapped to
  `create_listener_from_template` and `create_agent_generator_from_template`.
- **Tool annotations:** `GET` operations are annotated with `read_only_hint=True`. `DELETE`
  operations and `task_agent_by_agent_id` are annotated with `destructive_hint=True`.

## Enabling and usage

Enable the plugin and restart the server:

```shell
uv run consortium.py extension enable plugins/consortium_mcp
```

The server's pre-flight dependency syncer automatically installs the dependencies declared
in `consortium/extensions/plugins/consortium_mcp/pyproject.toml` on startup.

### Connecting an MCP client

1. Authenticate through `POST /api/login` to obtain a Bearer `access_token`.
2. Configure your MCP client with the Streamable HTTP endpoint:

   ```text
   http://<server-host>:<server-port>/mcp/
   ```

   (Use `https://` if the server has TLS enabled. Authenticated requests to `/mcp` redirect
   to `/mcp/`.)

3. Pass the header `Authorization: Bearer <access_token>` on all MCP requests.

## Security and lifecycle notes

- Every tool call forwards the caller's `Authorization` header to the underlying REST
  endpoint, where Consortium enforces that caller's RBAC permissions and session validity.
  No shared token is stored or reused across callers.
- Client IP information is preserved on dispatched ASGI requests so `RemoteHostMiddleware`
  host allowlist/denylist rules apply to MCP callers.
- Because the plugin registers an HTTP mount before server routing freezes, enabling,
  disabling, stopping, or unloading it requires a server restart.
