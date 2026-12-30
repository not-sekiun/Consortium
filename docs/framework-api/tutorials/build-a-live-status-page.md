# Build a Live Status Page

Operators often want a lightweight web view of active agents, recent tasks and recent
activity without standing up a separate web server or managing separate credentials.

In this tutorial you build a plugin that serves a status page directly on the Consortium
server. Operators log in on the page with their Consortium account, and it then refreshes
itself every few seconds. Only users whose role may read agents and tasks see anything.

**Services used:**

- [`extension_app`](../../reference/services/extension-app-service-reference.md) to serve the
  page and its data, and to enforce Consortium logins and permissions
- [`events`](../../reference/services/events-service-reference.md) to subscribe to live
  agent and task events
- [`agents`](../../reference/services/agents-service-reference.md) to list registered
  agents
- [`tasks`](../../reference/services/tasks-service-reference.md) to query recent task
  snapshots

This tutorial focuses on the services. For all HTTP registration rules (`include_router()`
vs. `mount()`, path validation and nested paths), see
[Serving HTTP from a Plugin](../plugins/building-a-plugin/plugin-http-endpoints.md).

## Project layout

Create a plugin directory under `consortium/extensions/plugins/live_status/`:

```
consortium/extensions/plugins/live_status/
├── manifest.json
├── plugin.py
└── static/
    └── index.html
```

`manifest.json`:

```json
{
  "entry_point": "plugin:Plugin",
  "enabled": true,
  "type": "plugin"
}
```

## Step 1: Serve a public page and protected data

A browser that opens a link sends no Consortium token, so a page that requires a login
cannot be opened directly. Split it in two instead:

- **The page** is a static file that holds no data. Mount it with `auth="public"`, so that
  anyone who can reach the server can load the login form.
- **The data** comes from a route added with `include_router()`, which always requires a
  logged-in user (HTTP `401` otherwise). `auth.requires(...)` also checks the role's
  permissions (HTTP `403` otherwise).

```python
self.services.extension_app.mount(
    "/live-status",
    StaticFiles(directory=self.root_directory / "static", html=True),
    auth="public",
)

auth = self.services.extension_app.auth
router = APIRouter(
    dependencies=[
        auth.requires(UserPermissions.READ_ALL_AGENTS),
        auth.requires(UserPermissions.READ_ALL_TASKS),
    ],
)


@router.get("/snapshot", operation_id="live_status_snapshot")
async def status_snapshot() -> dict:
    return await self._build_snapshot()


self.services.extension_app.include_router(router, prefix="/live-status/api")
```

The longest registered path wins, so requests under `/live-status/api` never reach the
public mount.

Register endpoints in `on_setup()`. Once the server has loaded its extensions, it rejects
new ones with `AppConfigurationFrozenError`. Keep `on_running()` waiting on
`self.stop_event`: while a plugin is not running, its endpoints answer HTTP `503`.

## Step 2: Subscribe to live events and clean up on teardown

Register a lightweight handler on `self.services.events` for the events you want in the
live feed, storing the newest entries in a bounded `collections.deque`:

```python
        self.environment.recent_events: deque[dict[str, str]] = deque(maxlen=25)

        for event_type in self.WATCHED_EVENTS:
            self.services.events.register_handler(
                event_type=event_type,
                event_handler=self._on_event,
            )
```

In `on_teardown()`, unsubscribe with `deregister_handler_from_all_and_wait()` so no
in-flight invocation runs after the plugin tears down:

```python
    async def on_teardown(self) -> None:
        await self.services.events.deregister_handler_from_all_and_wait(
            event_handler=self._on_event,
        )
```

Because `_on_event` only appends a small dictionary to an in-memory `deque`, it can be a
plain synchronous function. Keep synchronous event handlers fast: they run inline on the
event loop.

## Step 3: Query agents and recent tasks

Each request builds a fresh snapshot from `self.services.agents` and
`self.services.tasks`:

```python
    async def _build_snapshot(self) -> dict:
        agents = self.services.agents.get_all(sort="-datetime_last_checked_in")
        tasks = await self.services.tasks.get_all(
            sort="-datetime_created",
            limit=20,
        )
```

Notice the sync/async difference:

- `self.services.agents.get_all()` reads from the in-memory registry and is synchronous.
- `self.services.tasks.get_all()` queries the tasks database and is `async`.

## Step 4: Log in and refresh from the page

The page logs in with `POST /api/login`, the same endpoint the client uses, and sends the
token with each request for the snapshot:

```javascript
const response = await fetch("/live-status/api/snapshot", {
  headers: { Authorization: `Bearer ${token}` },
});
```

- The token is only kept in a variable, so reloading the page asks for a login again.
- Agents report their own hostname and user, so treat those as untrusted. Put them on the
  page with `textContent`, never `innerHTML`, so that a hostname with HTML in it is shown as
  text and not run.

## Complete code

`consortium/extensions/plugins/live_status/plugin.py`:

```python
from collections import deque
from datetime import datetime, timezone

from fastapi import APIRouter
from fastapi.staticfiles import StaticFiles

from consortium.api.models.enums import EventType, UserPermissions
from consortium.framework.plugins import BasePlugin


class Plugin(BasePlugin):
    label = "acme.plugins.live_status"
    name = "Live Status Page"
    description = (
        "Serves a status page of agents, recent tasks and live events to "
        "authorized users."
    )
    version = "0.1.0"
    compatible_framework_version = ">=0.1.0a1"
    authors = {"Your Name"}
    autostart = True

    WATCHED_EVENTS = (
        EventType.AGENT_REGISTERED,
        EventType.AGENT_DEREGISTERED,
        EventType.AGENT_TASKED,
        EventType.TASK_COMPLETED,
    )

    async def on_setup(self) -> None:
        self.environment.recent_events: deque[dict[str, str]] = deque(maxlen=25)

        for event_type in self.WATCHED_EVENTS:
            self.services.events.register_handler(
                event_type=event_type,
                event_handler=self._on_event,
            )

        self.services.extension_app.mount(
            "/live-status",
            StaticFiles(directory=self.root_directory / "static", html=True),
            auth="public",
        )

        auth = self.services.extension_app.auth
        router = APIRouter(
            dependencies=[
                auth.requires(UserPermissions.READ_ALL_AGENTS),
                auth.requires(UserPermissions.READ_ALL_TASKS),
            ],
        )

        @router.get("/snapshot", operation_id="live_status_snapshot")
        async def status_snapshot() -> dict:
            return await self._build_snapshot()

        self.services.extension_app.include_router(router, prefix="/live-status/api")

    async def on_running(self) -> None:
        await self.stop_event.wait()

    async def on_teardown(self) -> None:
        await self.services.events.deregister_handler_from_all_and_wait(
            event_handler=self._on_event,
        )

    def _on_event(self, event) -> None:
        self.environment.recent_events.appendleft(
            {
                "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "type": str(event.event_type),
                "message": event.message,
            }
        )

    async def _build_snapshot(self) -> dict:
        agents = self.services.agents.get_all(sort="-datetime_last_checked_in")
        tasks = await self.services.tasks.get_all(
            sort="-datetime_created",
            limit=20,
        )
        return {
            "agents": [
                {
                    "name": agent.name,
                    "agent_type": agent.agent_type,
                    "user": agent.user or "-",
                    "hostname": agent.hostname or "-",
                    "status": str(agent.status),
                }
                for agent in agents
            ],
            "tasks": [
                {
                    "command": task.command,
                    "status_text": task.status_text,
                }
                for task in tasks
            ],
            "recent_events": list(self.environment.recent_events),
        }
```

`consortium/extensions/plugins/live_status/static/index.html`:

```html
<!doctype html>
<html lang="en">
  <head>
    <meta charset="utf-8">
    <title>Live Status</title>
  </head>
  <body>
    <h1>Live Status</h1>
    <form id="login">
      <input name="username" placeholder="Username" autocomplete="username" required>
      <input name="password" type="password" placeholder="Password"
        autocomplete="current-password" required>
      <button>Log in</button>
    </form>
    <p id="message"></p>
    <main id="status" hidden>
      <h2>Agents</h2>
      <table id="agents"></table>
      <h2>Recent tasks</h2>
      <table id="tasks"></table>
      <h2>Recent events</h2>
      <table id="events"></table>
    </main>
    <script>
      const REFRESH_MILLISECONDS = 5000;
      const login = document.getElementById("login");
      const message = document.getElementById("message");
      const status = document.getElementById("status");
      let token = null;

      function fillTable(id, rows) {
        const lines = rows.map((cells) => {
          const line = document.createElement("tr");
          for (const cell of cells) {
            line.insertCell().textContent = cell;
          }
          return line;
        });
        document.getElementById(id).replaceChildren(...lines);
      }

      function askForLogin(reason) {
        message.textContent = reason;
        login.hidden = false;
        status.hidden = true;
      }

      async function refresh() {
        const response = await fetch("/live-status/api/snapshot", {
          headers: { Authorization: `Bearer ${token}` },
        });
        if (response.status === 403) {
          askForLogin("Your role may not read agents and tasks.");
          return;
        }
        if (!response.ok) {
          askForLogin(`Could not load the status (HTTP ${response.status}).`);
          return;
        }
        const snapshot = await response.json();
        fillTable("agents", snapshot.agents.map((agent) => [
          agent.name, agent.agent_type, `${agent.user}@${agent.hostname}`, agent.status,
        ]));
        fillTable("tasks", snapshot.tasks.map((task) => [task.command, task.status_text]));
        fillTable("events", snapshot.recent_events.map((event) => [
          event.timestamp, event.type, event.message,
        ]));
        message.textContent = `Updated ${new Date().toLocaleTimeString()}`;
        login.hidden = true;
        status.hidden = false;
        setTimeout(update, REFRESH_MILLISECONDS);
      }

      function update() {
        refresh().catch(() => askForLogin("The server cannot be reached."));
      }

      login.addEventListener("submit", async (event) => {
        event.preventDefault();
        const response = await fetch("/api/login", {
          method: "POST",
          body: new URLSearchParams(new FormData(login)),
        });
        if (!response.ok) {
          askForLogin("Login failed.");
          return;
        }
        token = (await response.json()).access_token;
        login.reset();
        update();
      });
    </script>
  </body>
</html>
```

## Try it out

1. Restart the server and open `http://127.0.0.1:9999/live-status/` in a browser. Change the
   address if your server uses another one.
2. Log in with an account whose role has `READ_ALL_AGENTS` and `READ_ALL_TASKS`. Connect or
   task an agent, and it shows up on the page within five seconds.
3. Log in with an account whose role lacks those permissions. The page says so and shows no
   data.
4. Request the data without a token to confirm that the server answers HTTP `401`:

   ```bash
   curl -i http://127.0.0.1:9999/live-status/api/snapshot
   ```

## Next steps

- [Serving HTTP from a Plugin](../plugins/building-a-plugin/plugin-http-endpoints.md) for
  mounting static frontends, nested mounts and internal API calls via
  `extension_app.call_api`.
- [Working with Services](../working-with-services.md) to explore the rest of
  `self.services`.
