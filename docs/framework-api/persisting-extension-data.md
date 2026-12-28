# Persisting Extension Data

Every extension has a JSON key/value store at `self.services.extension_database`, an
`ExtensionDatabaseService`. Its collection methods operate within the namespace
defined by the extension's [label](framework-api-overview.md#label).

Entries survive extension unloads. They survive server restarts only when the server
uses a [persistent database](../server-usage/server-configuration.md#database).
An in-memory database loses its entries when the server exits.

Uninstalling an extension deletes its entries, unless `--keep-data` is passed. Users can also
delete them with `consortium extension clear-data`. See
[Clearing stored data](../cli-usage/managing-extensions.md#clearing-stored-data). To make this
work, set `label` to a plain string in the extension's class.

The objects an extension creates share its namespace, so they all see the same data:

| Extension      | Objects with `self.services.extension_database`                        |
|----------------|--------------------------------------------------------------------------------|
| Listener       | The listener template and every listener created from it                       |
| Agent          | The agent template, every agent generator and build step                      |
| Agent handler  | The agent handler and every capability it runs                                 |
| Plugin         | The plugin                                                                     |
| Event hook     | The event hook                                                                 |

A capability always runs with the namespace of its agent handler, whichever agent profile
built the agent. For a reused capability, this is the namespace of the handler that
owns the agent's type.

## Collections, keys and values

Data is stored as JSON-serializable values organized into named **collections** of
key/value entries:

| Method / Property                                     | Description                                                                            |
|-------------------------------------------------------|----------------------------------------------------------------------------------------|
| `database.namespace`                                  | Read-only namespace string (the extension's `label`)                                   |
| `await database.put(collection, key, value)`          | Store or replace a JSON-serializable value                                             |
| `await database.get(collection, key, default=None)`   | Return the stored value, or `default` if absent                                        |
| `await database.delete(collection, key)`              | Delete an entry; returns `True` if it existed                                          |
| `await database.get_all(collection, key_prefix=None)` | Return all entries in a collection ordered by key, optionally filtered by `key_prefix` |
| `await database.get_all_collections()`                | Return the names of this extension's non-empty collections                             |
| `await database.clear_collection(collection)`         | Delete all entries in a collection; returns the count deleted                          |

```python
async def on_started(self) -> None:
    database = self.services.extension_database
    count = await database.get("metrics", "runs", default=0)
    await database.put("metrics", "runs", count + 1)
```

Collection names and keys must be non-empty strings of at most 255 characters
(`ExtensionStoreInvalidIdentifierError`), and values must be JSON-serializable
(`ExtensionStoreValueNotSerializableError`). Database availability and execution errors
raise `DatabaseNotStartedError` or `DatabaseOperationError`.

## The raw engine

For advanced cases, `self.services.extension_database.engine` exposes the raw SQLAlchemy
`AsyncEngine`. Using it bypasses namespacing and isolation completely. Prefer the
collection methods above, and if you create custom tables, prefix their names with your
extension's `label` and manage their migrations and cleanup yourself.
