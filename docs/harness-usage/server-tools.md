# Server Tools

The [server configuration](harness-configuration.md#servers-section) identifies the
servers available to the harness. The [permission mode](permissions.md) determines
how the harness handles each risk level.

| Tool | Description | Risk |
|------|-------------|------|
| `list_servers` | List the servers by name, and whether each is connected. | safe |
| `connect_server` | Connect to a server. The approval prompt shows its address and username. | risky, or forbidden for an unknown name |
| `disconnect_server` | Disconnect from a server. | safe |
| `find` | Say what a name, a hostname, a label or an ID (at least its first 4 characters) refers to, on all connected servers. It searches agents, listeners, agent generators, templates, tasks, stages, assets, artifacts and payloads. | safe |

These tools read from a connected server, and are all **safe**: `get_server_info`,
`get_server_config`, `list_agents`, `get_agent`, `list_tasks`, `get_task`,
`wait_for_task`, `list_listeners`, `get_listener`, `list_listener_templates`,
`get_listener_template`, `list_agent_templates`, `get_agent_template`,
`list_agent_generators`, `get_agent_generator`, `list_resources`, `get_resource` (the
last two take `resource: payload | artifact | asset`), `list_stages` and `get_stage`.

These tools modify state on a connected server, and are all **risky**:

- **Listeners:** `create_listener`, `update_listener`, `delete_listener`,
  `manage_listener` (`action: start | stop | cancel`)
- **Agent generators:** `create_agent_generator`, `update_agent_generator`,
  `delete_agent_generator`, `manage_agent_generator` (`action: start | stop | cancel`)
- **Agents and tasks:** `update_agent`, `delete_agent`, `task_agent`, `delete_task`
- **Repository metadata:** `update_resource`, `delete_resource`
  (`resource: payload | artifact | asset`)
- **Stages:** `create_stage`, `update_stage`, `delete_stage`

When a [`workspace` section](workspace.md) is configured, the agent also gets two repository transfer
tools: `download_resource` (`resource: payload | artifact | asset`) and `upload_asset`.
They are **risky** for valid workspace paths and **forbidden** for any path the
workspace file tools forbid (paths outside `root`, links, protected harness files,
`.git`, and hard links on downloads). Transfers are capped at 500 MiB and 600 seconds
and serialize with other calls on that server while in flight. `upload_asset` packs a
local directory into a ZIP archive automatically (up to 10,000 entries and 500 MiB)
while skipping links, hard-linked files, `.git`, and protected paths, and refuses to
bundle potential secret files inside a directory upload.

Every server tool except `list_servers` and `find` takes the server's name as its `server`
argument, so a permission rule can treat servers or resource types differently. For
example, this lets the agent connect to `lab` and start listeners on `lab` without
asking:

```yaml
permissions:
  rules:
    - tool: connect_server
      when:
        server: { eq: lab }
      risk: safe
    - tool: manage_listener
      when:
        server: { eq: lab }
        action: { eq: start }
      risk: safe
```

!!! warning
    A broad rule such as `tool: "*"` with `risk: safe` now also covers mutating server
    tools (`task_agent`, `delete_*`, `create_*`, `manage_*`, `update_*`, `upload_asset`,
    `download_resource`) on matching servers. Scope `safe` rules to specific tool names
    and `when:` conditions. Note also that a `safe` rule on `task_agent` matching only
    `command` (for example `command: { eq: shell }`) approves any value passed in
    `arguments`, and the shell-metacharacter guard does not inspect nested fields inside
    `arguments`.

In one-shot mode (`--prompt`) nobody can approve a connection, so with the default
`ask_risky` mode the agent has only the server connected to at startup unless a rule like
this one allows more.
