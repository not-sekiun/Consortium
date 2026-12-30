# Pagination

## Filtering, searching, sorting and paging lists

Every list route in the table below can filter, search, sort and page its list with
these parameters. Every parameter is optional, and without any the whole list is
returned.

| Parameter   | Behavior |
|-------------|----------|
| `id`        | Only the items with these IDs. Repeat it for several (`?id=<uuid1>&id=<uuid2>`), at most `100`. IDs that do not exist are left out. |
| `id_prefix` | Only items whose ID starts with this. Case and hyphens do not matter. `1` to `36` hex digits and hyphens, starting with a hex digit. |
| `search`    | Only items with this text in a search field, ignoring case. No character is a wildcard. |
| `sort`      | A field to sort by, or `-field` for descending. |
| `limit`     | The most items to return, from `1` to `1000`. A higher value is rejected, not capped. Without it, all matching items are returned. |
| `offset`    | How many matching items to skip. `0` or more. |

| List | `search` looks in | Other filters | `sort` |
|------|-------------------|---------------|--------|
| `GET /api/agents` | `name`, `description`, `hostname`, `user`, `remote_ip`, `local_ip` | `agent_type`, `status`, `listener_id` | `datetime_first_checked_in` (default), `datetime_last_checked_in`, `name`, each also with `-` |
| `GET /api/listeners` | `name`, `description` | `listener_type`, `status` | `datetime_created` (default), `name`, each also with `-` |
| `GET /api/agent-generators` | `name`, `description` | `agent_type`, `status` | `datetime_created` (default), `name`, each also with `-` |
| `GET /api/agent-templates` | `label`, `name`, `description` | `agent_type` | `label` (default), `name`, each also with `-` |
| `GET /api/listener-templates` | `label`, `name`, `description` | `listener_type` | `label` (default), `name`, each also with `-` |
| `GET /api/tasks` | `command` | `agent_id`, `status` | `datetime_created` (default), also with `-` |
| `GET /api/assets` | `name`, `description` | `user_account_id` | `datetime_created` (default), `name`, each also with `-` |
| `GET /api/artifacts` | `name`, `description` | `agent_id` | `datetime_created` (default), `name`, each also with `-` |
| `GET /api/payloads` | `name`, `description` | `agent_type` | `datetime_created` (default), `name`, each also with `-` |
| `GET /api/stages` | `name`, `description`, `key` | `resource_id`, `enabled` | `datetime_created` (default), `name`, each also with `-` |
| `GET /api/users` | `username`, `display_name` | `user_account_id` | `datetime_connected` (default), `username`, each also with `-` |
| `GET /api/user-accounts` | `username` | `role_id` | `username` (default), also with `-` |
| `GET /api/roles` | `name`, `description` | none | `name` (default), also with `-` |
| `GET /api/credentials` | `realm`, `username`, `description` | `realm`, `username`, `secret_type`, `status`, `tag`, `secret_hash`, `agent_id`, `artifact_id` | `datetime_first_seen` (default), `datetime_last_seen`, `username`, each also with `-` |
| `GET /api/remote-providers` | `provider_name` | none | none: the order they connected in |
| `GET /api/ws/channels` | nothing | none | none: the order they were opened in |

Remote providers and channels have no `sort` parameter. A channel has no text to search,
so any `search` returns no channels. The `user_account_id` of assets and the `agent_id`
of artifacts match what was recorded when the file was added, whether or not that
account or agent still exists.

Filtering credentials by `secret_hash` also requires the `REVEAL_CREDENTIAL_SECRET`
permission. A secret and its hash are never searched.

```text
GET /api/tasks?status=SUCCEEDED&search=download&sort=-datetime_created&limit=50
```

Different filters all have to match. The list is filtered and sorted before the page is
taken, and items with the same value are ordered by ID. Items created or deleted between
two requests can still shift a page, so an item can appear on two pages or on none. There
is no total count: ask for one item more than a page shows to learn whether there are
more. A value that a parameter does not accept gets a `422` response.

The Python client takes the same parameters in the `get_all_` method of each list, with
`ids` in place of `id`.

## Collection vs. detail responses

Collection endpoints return lists of the same Pydantic models as their detail endpoints,
but omit event log entries so total response sizes stay bounded:

- `GET /api/listeners`
- `GET /api/agent-generators`
- `GET /api/tasks`

Query the individual resource's detail endpoint to fetch its event log entries:

- `GET /api/listeners/{listener_id}`
- `GET /api/agent-generators/{agent_generator_id}`
- `GET /api/tasks/{task_id}`

## Event log query parameters

| Parameter | Default | Behavior |
|-----------|---------|----------|
| `limit`   | `10`    | Maximum number of event log entries to return. Must be greater than `0`. Values above `1000` are silently capped to `1000` rather than rejected. |
| `offset`  | `null`  | Starting index in the event log. When omitted (`null`), returns the tail (the latest `limit` entries). Negative values offset backward from the end of the log. |
