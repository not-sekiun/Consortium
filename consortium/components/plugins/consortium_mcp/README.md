# Consortium MCP

This proof of concept exposes the server's finalized REST operations as MCP tools
using FastMCP's Streamable HTTP transport.

The curated toolset excludes login, current-session logout, websocket ticket
issuance, asset uploads, and binary downloads. Administrative logout tools remain
available. Tool names use snake_case and stay within 56 characters. GET tools have
read-only annotations; DELETE tools and agent tasking have destructive annotations.

Install this plugin's dependencies into the server environment:

```powershell
uv pip install -r consortium/components/plugins/consortium_mcp/pyproject.toml
```

Set `"enabled": true` in this directory's `manifest.json`, then restart the server.
The plugin autostarts and reserves `/mcp` before HTTP configuration freezes. Changes,
including stopping or unloading this plugin, require a server restart.

Log in through `POST /api/login` with the usual username/password form fields.
Configure your MCP client with the Streamable HTTP URL
`http://localhost:9999/mcp/` and the header
`Authorization: Bearer <access_token>` from the login response. `/mcp` redirects to
`/mcp/` for authenticated requests.

Each tool call forwards the current caller's Bearer token to the real REST endpoint,
where Consortium enforces that caller's permissions. No shared token is configured.

## TODO

Update this README with new install instructions once we finalize the cli
