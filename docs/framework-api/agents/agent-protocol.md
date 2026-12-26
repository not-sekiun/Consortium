# Agent Protocol

This document describes what an agent binary must implement to communicate with a
Consortium listener. The framework defines the server-side protocol obligations (via
`ConnectedAgentsService`), but the wire protocol is defined by the listener
implementation. The protocol described here matches the built-in HTTP listener in
`consortium/extensions/listeners/consortium/http/`.

If you are writing an agent for a custom listener, replace the HTTP-specific details
with whatever transport your listener implements. The three obligations remain the same
regardless of transport: register, poll for tasks, and submit results.

---

## The three-message loop

An agent's runtime loop has three phases that repeat for its entire lifetime:

```
1. Registration (once, on first connection)
   Agent -> Listener: identity information
   Listener -> Agent: assigned agent_id

2. Check-in / task poll (repeated at a configured interval)
   Agent -> Listener: agent_id
   Listener -> Agent: next pending task message (TaskLaunchMessageModel or TaskInputMessageModel), or 204 No Content when idle

3. Result submission (once per completed task)
   Agent -> Listener: agent_id + task_id + output
   Listener -> Agent: acknowledgement
```

---

## 1. Registration

The agent must register before the framework will accept check-ins from it. Registration
associates the agent with a listener and creates its record in the framework.

### HTTP listener

**Request** (`RegistrationMessageModel`)

```
POST /register   (URL path is configurable via the listener's registration_url_paths option)
Content-Type: application/json

{
    "payload_id": "<uuid>",      # preferred: ID of the generated payload
    "agent_type": "<string>",    # fallback: agent type name (e.g. "recon_agent")
    "user":       "<string>",    # OS username running the agent
    "is_admin":   <bool>,        # elevated privileges
    "os":         "<string>",    # operating system string
    "version":    "<string>",    # OS version
    "arch":       "<string>",    # CPU architecture (e.g. "x86_64")
    "pid":        <int>,         # process ID
    "locale":     "<string>",    # system locale (e.g. "en-US")
    "local_ip":   "<string>",    # agent's local IP
    "hostname":   "<string>",    # agent's hostname
    "endpoint":   "<string>",    # optional: network endpoint string
    "remote_ip":  "<string>",    # optional: reachable IP address
    "agent_data": { ... }        # optional: additional structured agent metadata
}
```

The HTTP listener validates the JSON body against `RegistrationMessageModel`. Exactly
one of `payload_id` or `agent_type` must be present. Using `payload_id` is strongly
preferred: it links the agent back to the generated payload and allows the framework to
resolve the agent type automatically. All other fields are optional; if `endpoint` or
`remote_ip` are omitted, the HTTP listener populates them from the observed client
address.

In every message, characters that cannot be encoded as UTF-8 are replaced with `?`. An
agent can send them without meaning to: Python reports a Linux file name that is not UTF-8
this way.

**Response (200 OK)** (`RegistrationResponseMessageModel`)

```json
{
    "agent_id": "<uuid>"
}
```

The agent must store the returned `agent_id`. It is the agent's identity for all
subsequent requests.

**Response on failure (401 Unauthorized)**

The agent should disconnect and optionally retry after a delay.

---

## 2. Check-in and task retrieval

The agent polls the listener at a configurable interval to receive pending tasks. The
check-in is also how the framework records that the agent is alive (it updates
`datetime_last_checked_in`).

### HTTP listener

**Request**

```
GET /tasks   (URL path is configurable via tasks_url_paths)
Cookie: <agent_id>
```

The `Cookie` header carries the `agent_id` returned during registration.

Each `GET` request returns **at most one** pending task message (pulled sequentially via
`get_next_task_message_sequential(agent_id=agent_id, timeout=0)`). The response status
and `Content-Type` depend on whether a message is ready and whether it carries a binary
payload:

**Response when idle (204 No Content)**

Empty body. No task message is currently available; the agent should sleep for its
configured delay and poll again.

**Response with JSON-only message (200 OK, `Content-Type: application/json`)**

Returned when the next pending message has no binary payload (`payload is None`). The
body is a single JSON object serialized via `to_json()`:

- **Task launch (`TaskLaunchMessageModel`)**: starts a new task:

  ```json
  {
      "task_id":   "<uuid>",
      "command":   "<capability name>",
      "arguments": { "<option_name>": "<value>" },
      "data":      {}
  }
  ```

- **Task input (`TaskInputMessageModel`)**: delivers follow-up input to an already
  running multi-message task (note there is no `command` or `arguments` field):

  ```json
  {
      "task_id": "<uuid>",
      "data":    { ... }
  }
  ```

`to_json()` is the server-side serialization method. Agent implementations should depend
on the JSON object shapes shown above rather than on that Python method name:

- `task_id`: identifies the task; must be echoed back in all result messages for this task
- `command` (launch messages only): the capability name to execute (e.g. `"shell"`,
  `"info"`, `"download"`)
- `arguments` (launch messages only): the validated option values provided by the operator
- `data`: additional structured data; may be empty `{}`

**Response with binary payload (200 OK, `Content-Type: multipart/mixed; boundary=<boundary>`)**

Returned when a `TaskLaunchMessageModel` or `TaskInputMessageModel` carries a binary
payload (for example, a file chunk during an upload):

```
HTTP/1.1 200 OK
Content-Type: multipart/mixed; boundary=<boundary>

--<boundary>
Content-Disposition: form-data; name="json"
Content-Type: application/json

{"task_id": "<uuid>", "data": {"type": "chunk"}}
--<boundary>
Content-Disposition: form-data; name="payload"
Content-Type: application/octet-stream

<binary data>
--<boundary>--
```

Binary payloads (`payload`) are excluded from `to_json()` and transmitted in the
`payload` part alongside the `json` metadata part.

**Response on failure (401 Unauthorized)**

The agent should treat this as a de-registration signal and either reconnect (
re-register)
or exit, depending on its configuration.

---

## 3. Result submission

After executing a task (or when a task fails), the agent submits a result. The result
must include the `task_id` returned in the original task message.

### HTTP listener (JSON-only result)

**Request**

```
POST /results   (URL path is configurable via results_url_paths)
Content-Type: application/json
Cookie: <agent_id>

{
    "task_id": "<uuid>",
    "success": <bool>,
    "message": "<string>",
    "data":    { ... }
}
```

- `task_id`: matches the task being completed
- `success`: `true` if the task succeeded, `false` otherwise
- `message`: human-readable output or error description
- `data`: structured output; may be empty `{}`

**Response (200 OK)**

The listener responds with status 200 and an empty body. The agent can discard the
response body.

### HTTP listener (binary payload result)

When a task produces binary output (file download, screenshot, etc.), the agent uses
multipart form data:

**Request**

```
POST /results
Content-Type: multipart/form-data; boundary=<boundary>
Cookie: <agent_id>

--<boundary>
Content-Disposition: form-data; name="json"
Content-Type: application/json

{"task_id": "<uuid>", "success": true, "message": "...", "data": {}}

--<boundary>
Content-Disposition: form-data; name="payload"
Content-Type: application/octet-stream

<binary data>
--<boundary>--
```

The `json` part carries the result metadata. The `payload` part carries the raw binary.

---

## Multi-message tasks

Some capabilities require more than one round trip. A file download capability, for
example, expects the agent to send a series of messages after the initial task is
dispatched:

```
Server (sends)  -> Agent: TaskLaunchMessageModel  {command: "download", arguments: {source: "/etc/passwd"}}
Agent  (sends)  -> Server: {success: true, data: {type: "file", path: "/etc/passwd", size: 1024}}
Agent  (sends)  -> Server: {success: true, data: {type: "chunk"}, payload: <binary chunk>}
Agent  (sends)  -> Server: {success: true, data: {type: "end_of_transfer"}}
```

The capability's `on_execute()` method calls `await self.recv_from_agent()` once per
expected message. Each call blocks until the agent submits a result message with the
matching `task_id`. The agent must therefore submit multiple result messages for the
same `task_id` until the exchange is complete.

The wire format for each additional message is the same as a normal result submission.

---

## Protocol implementation checklist

When implementing an agent for a custom listener, ensure the agent:

- [ ] Sends a registration message on startup and stores the returned `agent_id`
- [ ] Re-registers if the server responds with 401 Unauthorized to a check-in
- [ ] Polls for tasks at a configurable interval (with optional jitter)
- [ ] Executes each received task concurrently or sequentially (depending on the
  capability)
- [ ] Submits a result for every task received, even on failure
- [ ] Echoes back the `task_id` from the task message in every result message
- [ ] Handles multi-message exchanges by submitting multiple results with the same
  `task_id` until the server capability signals completion
- [ ] Disconnects gracefully when the listener stops sending responses

---

## Complete HTTP agent loop (pseudocode)

```python
# Registration
response = post("/register", {
  "payload_id": PAYLOAD_ID,
  "user": os.getlogin(),
  "is_admin": is_admin(),
  "os": platform.system(),
  "hostname": socket.gethostname(),
  ...
})
agent_id = response["agent_id"]

# Main loop
while True:
    # Poll for the next pending task message
    status, content_type, body = get("/tasks", headers={"Cookie": agent_id})
    if status == 204:
        sleep(SLEEP_TIME + random_jitter(SLEEP_TIME_JITTER))
        continue
    if status == 401:
        # De-registered or invalid agent ID: re-register or exit
        break

    # Decode either a plain JSON message or a multipart/mixed message with a binary payload
    if content_type.startswith("multipart/mixed"):
        message, payload = parse_multipart(content_type, body)
    else:
        message, payload = json.loads(body), None

    # A launch message carries "command"; follow-up TaskInputMessageModel messages carry
    # only "task_id" and "data" (plus optional binary payload) for an active task.
    if "command" in message:
        result = execute(message["command"], message.get("arguments", {}), payload)
        post(
            "/results",
            {
                "task_id": message["task_id"],
                "success": result.success,
                "message": result.message,
                "data": result.data,
            },
            headers={"Cookie": agent_id},
        )
    else:
        deliver_input_to_running_task(message["task_id"], message.get("data", {}), payload)
```
