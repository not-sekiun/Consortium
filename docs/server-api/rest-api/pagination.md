# Pagination

## Collection vs. detail responses

Collection endpoints return lists of the same Pydantic models as their detail endpoints,
but omit event log entries so total response sizes stay bounded:

- `GET /api/listeners/all`
- `GET /api/agent-generators/all`
- `GET /api/tasks/all`

Query the individual resource's detail endpoint to fetch its event log entries:

- `GET /api/listeners/{listener_id}`
- `GET /api/agent-generators/{agent_generator_id}`
- `GET /api/tasks/{task_id}`

The same query parameters are also accepted on `POST /api/agents/{agent_id}/tasks` for the
initial `TaskModel` response.

## Event log query parameters

| Parameter | Default | Behavior |
|-----------|---------|----------|
| `limit`   | `10`    | Maximum number of event log entries to return. Must be greater than `0`. Values above `1000` are silently capped to `1000` rather than rejected. |
| `offset`  | `null`  | Starting index in the event log. When omitted (`null`), returns the tail (the latest `limit` entries). Negative values offset backward from the end of the log. |
