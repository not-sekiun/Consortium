# Plugin Conventions

## Private methods

Underscore-prefixed methods are private: they are internal helpers that are not intended
to be called from outside the class. Public methods have no prefix and form the plugin's
intended interface.

```python
async def on_running(self) -> None:
    while True:
        agents = self.services.agents_service.get_all_agents()
        # _build_report is private: internal to this class
        self.logger.info(self._build_report(agents))
        ...


def _build_report(self, agents: list) -> str:
    # Private helper: formats agent data for the log line
    if not agents:
        return "No agents currently registered."
    lines = [f"Registered agents ({len(agents)}):"]
    for agent in agents:
        lines.append(f"  - {agent.name}")
    return "\n".join(lines)
```

Helpers that do not need access to `self` should be `@staticmethod`:

```python
@staticmethod
def _format_agent_line(agent) -> str:
    return f"  [{agent.agent_id}] {agent.name}"
```

## What lives on self

Every plugin instance has these attributes:

| Attribute                    | Type              | Description                                                  |
|------------------------------|-------------------|--------------------------------------------------------------|
| `self.plugin_id`             | `uuid.UUID`       | Unique identifier for this plugin instance                   |
| `self.name`                  | `str`             | Display name from the class attribute                        |
| `self.label`                 | `str`             | Stable label from the class attribute                        |
| `self.description`           | `str`             | Description from the class attribute                         |
| `self.version`               | `Version`         | Parsed version from the `version` class attribute            |
| `self.autostart`             | `bool`            | Whether this plugin starts with the server                   |
| `self.status`                | `Status`          | Current lifecycle status, with `.state` for the state string |
| `self.stop_event`            | `asyncio.Event`   | Set when `stop()` is called                                  |
| `self.environment`           | `SimpleNamespace` | Mutable runtime state namespace                              |
| `self.services`              | `SimpleNamespace`       | Framework services namespace                                 |
| `self.app_service`           | `PluginAppService`      | Server-bound HTTP route/mount registration service           |
| `self.database`              | `PluginDatabaseService` | Namespaced persistent JSON key/value store for this plugin   |
| `self.logger`                | `loguru.Logger`         | Plugin-scoped logger                                         |
| `self.root_directory`        | `pathlib.Path`          | Path to this plugin's source directory                       |

Do not set attributes directly on `self` for runtime state. Use `self.environment`
instead. Framework-managed attributes like `self.stop_event` and `self.status` should
be read but not replaced.

## Persisting plugin data (`self.database`)

When the server loads a plugin, it binds a `PluginDatabaseService` instance to
`self.database`, scoped to a namespace fixed to the plugin's `label`. A plugin can only
read and modify entries in its own namespace, and stored data persists across server
restarts and plugin unloads.

Data is stored as JSON-serializable values organized into named **collections** of
key/value entries:

| Method / Property | Description |
|---|---|
| `self.database.namespace` | Read-only namespace string (the plugin's `label`) |
| `await self.database.put(collection, key, value)` | Store or replace a JSON-serializable value |
| `await self.database.get(collection, key, default=None)` | Return the stored value, or `default` if absent |
| `await self.database.delete(collection, key)` | Delete an entry; returns `True` if it existed |
| `await self.database.get_all(collection, key_prefix=None)` | Return all entries in a collection ordered by key, optionally filtered by `key_prefix` |
| `await self.database.list_collections()` | Return the names of this plugin's non-empty collections |
| `await self.database.clear_collection(collection)` | Delete all entries in a collection; returns the count deleted |

```python
async def on_started(self) -> None:
    count = await self.database.get("metrics", "runs", default=0)
    await self.database.put("metrics", "runs", count + 1)
```

Collection names and keys must be non-empty strings of at most 255 characters
(`PluginStoreInvalidIdentifierError`), and values must be JSON-serializable
(`PluginStoreValueNotSerializableError`). Database availability and execution errors
raise `DatabaseNotStartedError` or `DatabaseOperationError`.

For advanced cases, `self.database.engine` exposes the raw SQLAlchemy `AsyncEngine`.
Using it bypasses namespacing and isolation completely—prefer the collection methods
above, and if you create custom tables, prefix their names with your plugin's `label`
and manage their migrations and cleanup yourself.

See the [Complete Plugin Example](complete-plugin-example.md) for all of these concepts
combined into one plugin.
