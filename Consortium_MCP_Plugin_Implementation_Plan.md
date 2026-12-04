# Consortium MCP Plugin Implementation Plan

Add MCP support as an optional Consortium plugin. The plugin will serve a configurable Streamable HTTP endpoint and adapt the existing REST API, allowing compatible agent hosts to discover and invoke operations while retaining Consortium's authentication, permissions, validation, and response handling.

Project: `C:\Users\angus\Desktop\Consortium`

## Architecture

Use the existing plugin lifecycle to own the MCP server and its HTTP client:

```text
Agent host
    |
    | MCP requests
    v
MCP server plugin
    |
    | Authenticated REST requests
    v
Consortium REST API
    |
    v
Existing services and server state
```

For the initial implementation, give MCP its own configurable HTTP port. Consortium's plugin interface currently exposes services but has no public HTTP application registration mechanism. The main FastAPI application is private as `Server._app`.

Use `FastMCP.from_openapi()` with an HTTP client configured for Consortium's REST base URL. This permits automatic operation generation without reaching into the private FastAPI application or duplicating endpoint handlers.

MCP access through REST does not preserve REPL aliases or other interpreter context. Persistent REPL driving remains a separate integration and can later be exposed through additional MCP tools.

## Relevant framework code

| File relative to the project | Relevance |
| --- | --- |
| `consortium/framework/plugins/base_plugin.py` | Plugin metadata, injected services, and lifecycle hooks. |
| `consortium/framework/_core/components/component_life_cycle.py` | Actual start, stop, cancellation, and task behavior. |
| `consortium/server/services/plugins_service.py` | Discovery, autostart, reload, and lifecycle management. |
| `consortium/server/server_component_dependency_syncer.py` | Dependency discovery for enabled components. |
| `consortium/server/server.py` | FastAPI ownership, operation IDs, startup order, and shutdown. |
| `consortium/server/server_middleware.py` | REST authentication, host restrictions, and shutdown checks. |
| `consortium/server/server_dependencies.py` | Current-user resolution and endpoint permission checks. |

## Plugin structure

```text
consortium/components/plugins/mcp_server/
├── manifest.json
├── pyproject.toml
├── plugin.py
├── server.py
├── api_adapter.py
├── config.py
└── README.md
```

- `manifest.json`: follow the existing `entry_point` and `enabled` convention.
- `pyproject.toml`: declare FastMCP and any directly used HTTP client dependency. Select and test compatible versions with the project's Python and FastAPI versions.
- `plugin.py`: implement `BasePlugin`, metadata, startup, shutdown, and cleanup.
- `server.py`: construct MCP tools and own the HTTP transport.
- `api_adapter.py`: retrieve OpenAPI, configure REST requests, and preserve caller identity.
- `config.py`: validate the bind address, port, MCP path, REST base URL, request timeouts, startup deadline, and shutdown deadline.
- `README.md`: document enabling the plugin, connection settings, authentication, and operation discovery.

Keep credentials out of public plugin metadata and tool arguments. Configure the REST destination explicitly; a server bind address such as `0.0.0.0` is not a suitable client destination.

## Implementation sequence

1. **Create the plugin skeleton and configuration.** Follow the existing component conventions and dependency discovery mechanism. Separate configuration validation from opening network resources so invalid settings fail clearly.

2. **Implement the REST adapter.** Retrieve `/openapi.json` after the REST server becomes reachable. Use its existing operation IDs as the starting point for MCP tool names. Set bounded request timeouts and retain useful validation and permission error details in tool results. Handle binary responses and uploads explicitly rather than assuming every operation returns JSON.

3. **Integrate authentication.** Authenticate MCP callers and associate each with an appropriate Consortium user session. Execute REST operations under that identity. Avoid a shared administrator credential or a mutable global authorization header, which could mix users during concurrent calls. Define the credential mapping explicitly; automatic header forwarding must not be assumed. For the first version, document the connection credentials required by supported agent hosts. Existing Consortium login does not by itself provide MCP OAuth discovery or automatic login.

4. **Generate and organize tools.** Build the initial operation catalog from OpenAPI. Keep tool exposure policy separate from HTTP transport and REST dispatch so it can evolve independently. Use explicit names and descriptions for common operations. For a large catalog, consider a small initial tool set plus operation discovery and invocation tools; validate discovered operation arguments against the corresponding schema. Full authorized API coverage does not require placing every schema into the agent's initial tool list.

5. **Implement the asynchronous server lifecycle.** Use the running event loop and track every owned task. Keep MCP HTTP transport, client cleanup, and server signal handling under the plugin's lifecycle rather than introducing another process-level entry point.

6. **Add focused integration tests and connection documentation.** Verify the behavior below using isolated fixtures. Supply a concrete agent-host connection example with the MCP URL and required authentication configuration.

## Lifecycle behavior

| Hook or exit path | Required behavior |
| --- | --- |
| `on_started()` | Validate configuration and prepare local resources. Return without waiting for the main REST listener. |
| `on_running()` | Wait for REST readiness with a bounded deadline, retrieve OpenAPI, construct MCP, and serve requests. Log readiness only after MCP is actually accepting connections. |
| `on_stopped()` | Request graceful transport shutdown and drain outstanding work within a deadline. |
| Cancellation or failure | Close the HTTP client, stop owned server tasks, and release sockets through reliable cleanup. |
| Restart | Create fresh resources and rebuild the operation catalog. |

Plugins start inside the main FastAPI lifespan, before Uvicorn finishes startup. Blocking `on_started()` on a network request to Consortium could prevent the REST server from becoming ready. Network readiness work therefore belongs in `on_running()`.

The component lifecycle calls `on_stopped()` before setting `stop_event`. The stop hook must signal the transport directly; it must not wait for `stop_event` before returning. Design cleanup to be safe when startup only partially completed and when stop, cancellation, or failure triggers resource release.

The framework marks the plugin as running before application-specific readiness work completes. Expose MCP readiness clearly in logging or plugin status information, and turn a startup timeout into an explicit failure rather than leaving an apparently running but unusable plugin.

## Verification

- Connect with an MCP client, discover operations, and invoke a harmless REST operation successfully.
- Confirm that missing credentials, invalid credentials, and insufficient permissions produce the expected failures.
- Run concurrent calls as different users and verify that identity and permissions remain isolated.
- Verify startup when REST is initially unavailable and failure when the readiness deadline expires.
- Stop and restart the plugin, confirming that the port is released and no old tasks or clients remain.
- Cancel during startup and during an active request, confirming bounded cleanup.
- Check representative validation errors, empty responses, pagination, and any supported file operations.
- Use the repository's isolated API test fixtures so tests do not modify normal server data.

## Optional integration with the existing HTTP port

If MCP must be available at the main server's `/mcp` path, first add a public ASGI extension registration mechanism to the framework. It should define mount ownership, activation, removal or deactivation, lifespan entry and exit, and interaction with existing authentication middleware.

The plugin would register its MCP ASGI application through that interface. Avoid having a plugin mutate `server._app` directly or assuming that mounting a child application automatically manages its lifespan. This is a separate framework change from the initial plugin with its own port.

## Completion criteria

Enabling the plugin starts a documented MCP endpoint that an agent host can connect to with configured credentials. Operations preserve Consortium user permissions, tool discovery is usable, startup and shutdown are reliable, and the plugin can be stopped and restarted without restarting Consortium.

References: [FastMCP OpenAPI integration](https://gofastmcp.com/integrations/openapi) and [FastMCP FastAPI integration](https://gofastmcp.com/integrations/fastapi).
