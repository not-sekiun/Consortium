# Resource Workflows

## Templates, instances, and lifecycles

Listeners and agent generators follow a two-step creation and execution workflow:

1. **Inspect templates** via `GET /api/listener-templates` or
   `GET /api/agent-templates` to read each template's `options` schema.
2. **Create an instance from a template** via `POST /api/listeners` with the template's
   `listener_template_id`, or `POST /api/agent-generators` with its `agent_template_id`,
   in the request body (`201 Created`).
3. **Control execution** via the instance's lifecycle endpoints:
   - `POST /api/listeners/{listener_id}/start` or
     `POST /api/agent-generators/{agent_generator_id}/start`
   - `POST /api/listeners/{listener_id}/stop` or
     `POST /api/agent-generators/{agent_generator_id}/stop`: requests graceful shutdown;
     the runnable (or remote provider) may refuse the stop.
   - `POST /api/listeners/{listener_id}/cancel` or
     `POST /api/agent-generators/{agent_generator_id}/cancel`: forces immediate
     termination.

## Required option defaults over REST

Interactive clients pre-fill option defaults from template metadata. When calling the REST
API directly to instantiate a listener or agent generator, every **required** option must
be supplied explicitly in `options`, even if the template defines a `default_value`.
Optional options fall back to their defaults when omitted.

## Asynchronous execution

Starting a listener, starting an agent generator, and queuing a task on an agent
(`POST /api/agents/{agent_id}/tasks`) trigger asynchronous work. To observe state
transitions, build progress, or task results:

- Subscribe to the
  [Events WebSocket API](../events-websockets-api/events-websocket-api-overview.md) for
  real-time push notifications, or
- Poll the resource's detail endpoint (`GET /api/listeners/{listener_id}`,
  `GET /api/agent-generators/{agent_generator_id}`, or `GET /api/tasks/{task_id}`).
