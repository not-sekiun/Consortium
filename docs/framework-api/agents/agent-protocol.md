# Agent Protocol

This document has two halves:

1. **The abstract protocol**: the transport-agnostic contract between Consortium, any
   listener, and any agent, regardless of wire format (HTTP, DNS, ICMP, SMB, TCP,
   WebSockets, or custom covert channels).
2. **The built-in HTTP wire binding**: the concrete HTTP encoding implemented by
   `consortium/extensions/listeners/consortium/http/`.

If you are writing an agent for a custom listener, keep the abstract protocol intact and
replace the HTTP-specific framing with whatever transport your listener implements.

---

## Abstract protocol model

Consortium deliberately keeps its core network surface minimal. Complexity is opt-in:
only what every agent and listener must share lives in the framework protocol, and all
command-specific orchestration lives inside paired capabilities.

### The three task message primitives

Once an agent has registered and holds an `agent_id`, every task exchange uses only
three message types, each tagged with `task_id`:

| Message | Direction | Purpose | Framework vs capability ownership |
|---|---|---|---|
| `TaskLaunchMessage` | Server -> Agent | Starts a task with `task_id`, `command`, validated `arguments`, and optional `data` / `payload` | Framework-owned handshake (every capability must be dispatched) |
| `TaskInputMessage` | Server -> Agent | Sends follow-up `data` and optional `payload` to an already running task | Opaque pipe owned by the capability pair |
| `TaskOutputMessage` | Agent -> Server | Sends a result or stream frame (`success`, `message`, `data`, optional `payload`) back to the task | Opaque pipe owned by the capability pair |

After `TaskLaunchMessage` binds a server-side `BaseAgentCapability` to its matching agent
handler, the framework gets out of the way. Whether a command is one-shot (`ls`, `pwd`),
an outgoing stream (`upload`), an incoming stream (`download`), a lock-step exchange
(`ping`), or a full-duplex session is decided entirely by the two halves of that
capability inside `data` and `payload`.

### Delivery modes and agent execution models

A listener chooses how to pull downlink messages from `ConnectedAgentsService` based on
how its agents execute tasks:

- **Sequential agents** (`get_next_task_message_sequential` /
  `drain_task_messages_sequential`): execute one task to completion before receiving the
  next task's `TaskLaunchMessage`. While task `A` is active, every downlink message
  delivered to the agent belongs to `A`.
- **Concurrent / multiplexed agents** (`get_next_task_message_any` /
  `drain_task_messages_any`): run multiple tasks simultaneously (for example in threads,
  goroutines, or async tasks) and route each incoming message by `task_id` to a per-task
  inbox.

### Cancellation, preemption, and error recovery

Task cancellation (`task cancel <task_id>`) is strictly **server-side**. There is **no**
fourth cancel message model in the core protocol:

- When a **QUEUED** task is cancelled, its launch message is discarded before delivery;
  the agent never sees it.
- When a **RUNNING** task is cancelled, the server cancels the server-side capability
  (`asyncio.CancelledError`), discards any undelivered outbound messages, marks the task
  `CANCELLED`, and unblocks the agent's outbox queue. The server does not transmit a
  cancel frame to the agent.

Because server crashes, dropped links, capability failures, and unilateral `task cancel`
all look the same on the wire (the server stops participating in `task_id`), the
abstract protocol defines clean recovery rules for both sides without adding wire types:

1. **Late uplinks are non-errors (server guarantee).**
   `ConnectedAgentsService.dispatch_task_output_message()` always validates the agent,
   records a check-in, and routes the output if the task is running. If the task is no
   longer running (completed, cancelled, or unknown), it logs and drops the output and
   returns `False` instead of raising an exception. Simple or unidirectional listeners
   can ignore the return value and acknowledge the agent normally so a cancelled task
   never tears down the agent session. Bidirectional transports that support per-task
   NACKs can opt in by inspecting the returned `bool`.
2. **Sequential agents preempt on a new `TaskLaunchMessage`.**
   Under sequential delivery, receiving a `TaskLaunchMessage` for task `B` while waiting
   for a `TaskInputMessage` for task `A` is unambiguous proof that the server has ended
   task `A` (via cancellation, a server-side failure, or restart). A sequential agent
   must unwind task `A` cleanly (closing any open file handles or local resources) and
   dispatch task `B` immediately rather than raising a protocol error or dropping `B`.
   Symmetrically, any stray `TaskInputMessage` received while idle at the top-level loop
   (or for a different `task_id`) must be ignored and logged, never treated as a fatal
   session error.
3. **Concurrent agents opt in to remote job killing via a capability.**
   In a concurrent agent, a cancelled task never blocks other tasks: late outputs are
   dropped by the server, and active bulk transfers guard themselves with inactivity
   timeouts. If a concurrent implant needs active remote termination of long-lived jobs
   (blocking subprocesses, port scans, or idle interactive sessions), it exposes an
   opt-in capability (for example `cancel_job(task_id=...)`) delivered as a normal
   `TaskLaunchMessage` that triggers the target job's local cancellation handle.
4. **Push-loop capabilities can pace with windowed ACKs.**
   A capability that pushes many `TaskOutputMessage` frames without reading downlink
   (such as a large file download) will otherwise keep uploading until EOF after a
   server-side cancel. To make a large push stream stoppable over any transport without
   new wire models, have the capability pair exchange a `TaskInputMessage` ACK
   (for example `data={"type": "ack"}`) every N chunks and an explicit
   `data={"type": "abort"}` on server-side errors. On cancel, the agent stops at the next
   window boundary and yields cleanly on preemption or timeout.

---

## Built-in HTTP wire binding

The sections below describe the concrete HTTP wire protocol implemented by
`consortium/extensions/listeners/consortium/http/`.

### The three-message loop

An agent's runtime loop has three phases that repeat for its entire lifetime:

```
1. Registration (once, on first connection)
   Agent -> Listener: identity information
   Listener -> Agent: assigned agent_id

2. Check-in / task poll (repeated at a configured interval)
   Agent -> Listener: agent_id
   Listener -> Agent: next pending task message (TaskLaunchMessageModel or TaskInputMessageModel), or 204 No Content when idle

3. Result submission (once per completed task, or per frame in multi-message tasks)
   Agent -> Listener: agent_id + task_id + output
   Listener -> Agent: acknowledgement (200 OK; late results for ended tasks are dropped server-side)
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
- [ ] Re-registers if the server rejects the `agent_id` (for example 401 Unauthorized on HTTP)
- [ ] Polls or listens for downlink messages (`TaskLaunchMessage` and `TaskInputMessage`)
- [ ] Executes each received task sequentially or concurrently (matching the listener's delivery mode)
- [ ] Submits `TaskOutputMessage` results echoing back the originating `task_id`, even on failure
- [ ] For sequential agents: preempts an in-flight input-waiting task and cleans up local resources if a new `TaskLaunchMessage` arrives, and ignores stray `TaskInputMessage` frames while idle
- [ ] For concurrent agents: routes messages by `task_id`, ignores stray `TaskInputMessage` frames for finished tasks, and optionally exposes a `cancel_job` capability if remote job killing is needed
- [ ] Disconnects gracefully when the listener stops sending responses

---

## Complete HTTP agent loop (pseudocode)

```python
class TaskPreemptedError(Exception):
    def __init__(self, next_launch):
        self.next_launch = next_launch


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

# Main loop (sequential agent)
pending_launch = None
while True:
    if pending_launch is not None:
        message, payload = pending_launch
        pending_launch = None
    else:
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

        # Ignore stray TaskInputMessage frames that arrive while no task is active
        if "command" not in message:
            continue

    # Execute the capability. Inside multi-message capabilities, if a poll for
    # TaskInputMessage receives a new TaskLaunchMessage instead, raise
    # TaskPreemptedError(next_launch) so finally-blocks release local resources and the
    # next task runs immediately without re-registering.
    try:
        execute(message["task_id"], message["command"], message.get("arguments", {}), payload)
    except TaskPreemptedError as exc:
        pending_launch = exc.next_launch
```
