# C-session-transport: Session ownership, REST transport and startup infrastructure

Reviewed at commit 149f5f88a76327a6566a3f132c029277d7fff57e on 2026-10-02. Effort: high.

Files: exact C-session-transport scope in ../progress.json, 17 files and 1,996 LOC. Client, BaseInterpreter and selected websocket connection methods were inspected only to confirm ownership and error-handling connections.

## Final status (2026-11-25)

The following disposition supersedes earlier status notes. See the
[final summary](../SUMMARY.md) for implementation details, regression links, the
478-test result and scoped live-server validation.

| Finding | Final disposition |
| --- | --- |
| C1 | Implemented: transport rollback and independent local cleanup |
| C2 | Implemented: response/stream ownership |
| C3 | Implemented: preferred shared REST boundary and recovery |
| C4 | Implemented (uncommitted on `fix/client-password-logging`): credential reprs and REST response logging redacted |

C3 uses the preferred refactor from `a2d435b2`: login fields and JSON decoding are
validated, while successful JSON values are returned without endpoint-specific root-shape
validation. HTTP 204 or an explicit zero content length returns `None`; HTTP 202 JSON
null responses are valid. Local `close()` is idempotent; `ClientSession.disconnect()`
requires a connected session following `6115adbd`.

C4 is addressed on `fix/client-password-logging`: `ClientConfig`, `ClientSession`, and
`RestAPI` store passwords as `SecretStr` and include the masked password field in their
reprs. CLI parsing wraps passwords before the connection flow, whose internal parameters
require `SecretStr`. Session creation and password updates preserve the wrapper, with
plaintext retrieved only for login requests and explicit password display. REST requests
log once when their response context exits, including failures, with method, URL, status,
length, and total duration without response bodies. All request logs use DEBUG,
including rejected statuses and transport failures.
`start_client` disables `show_locals` in crash tracebacks.

## Original finding evidence (2026-10-02)

The defect descriptions, suggested fixes, line numbers and static verification limits
below describe the original reviewed snapshot. Implemented rows above are closed by the
final implementation; design suggestions below are not an additional pending work list.

### C1 [SEV: med] Session acquisition and release depend on successful authentication and remote cleanup

- **File:** consortium/client/client_rest_api.py:78, 93-163; consortium/client/client_session.py:48-80; consortium/client/client_sessions_service.py:65-86, 89-105; consortium/client/client_websockets_events_api.py:125-153.
- **Category:** design
- **What:** RestAPI allocates its HTTP session in its constructor, but its only public close operation refuses to run before login. Failed login closes that allocation only for ClientConnectionError; invalid credentials, malformed responses and cancellation have no rollback. ClientSession only rolls back websocket connection failures belonging to WebsocketsAPIError. Release is also sequential and fallible: websocket disconnect must succeed before REST disconnect, and logout must succeed or produce one of two accepted errors before the HTTP session is closed. The service removes its record only after all disconnect work succeeds. Thus logical authentication, local resource ownership and successful remote logout are treated as one state even though they can diverge.
- **Failure scenario:** A 401 during initial login raises before closing the HTTP session; create_client_session never registers or returns the partially initialized object, leaving no service-owned cleanup path. In a separate teardown case, websocket close succeeds and logout returns 500. The HTTP session remains open, ClientSession.connected remains true, and the service retains the entry. Retrying removal now fails at websocket disconnect because that transport is already marked disconnected, before reaching the remaining REST cleanup.
- **Fix:** Provide an idempotent local close operation that works after partial initialization and independently of authentication. Acquire transports within an explicit async lifetime and roll back every failed/cancelled acquisition, using finally or an async exit stack. Treat remote logout as a separately reportable attempt, while still closing local resources and clearing credentials. Give every acquired transport a cleanup opportunity and define when a failed teardown removes or marks the registry entry. Decide explicitly whether session objects are single-use or recreate their HTTP transport on reconnect; currently disconnect closes the constructor-created transport permanently.
- **Confidence / verification:** High from the explicit exception branches, close sites and state assignments. The websocket implementation wraps handshake rejection but not every connection failure; cancellation alone is sufficient to establish the missing general rollback. This is session/transport ownership, distinct from A2's interpreter hook cleanup.

### C2 [SEV: med] HTTP responses have no deterministic release boundary on early exit

- **File:** consortium/client/client_rest_api.py:101-127, 640-649, 733-742, 784-817, 900-934.
- **Category:** design
- **What:** Login, ordinary requests and streaming downloads await a ClientResponse directly, without an async context manager or a finally that releases it. Ordinary successful JSON reads consume their bodies, but early status handling and interrupted downloads do not have the same guarantee. The streaming helper yields while holding a response and has no release action even when its generator is explicitly closed. Three forwarding download generators further obscure which object the caller must close.
- **Failure scenario:** A download consumer cancels or stops consuming a resource before EOF, for example after its destination write fails. Closing the generator unwinds without closing the response, so an unread response can retain its connection until library cleanup or session shutdown. A nonempty 401 login response follows another early-exit path with no body read or explicit release. Repeated interrupted operations can accumulate retained transport resources in a long-lived client; exact retention depends on body arrival and library finalization.
- **Fix:** Scope each request with the HTTP response context manager, including status checks and decoding. For downloads, expose a clearly owned stream context or ensure the public generator and forwarding layers propagate close to the underlying generator, with a finally that closes the response. Document the consumer's early-exit contract. Keep response lifetime separate from C1's whole-session lifetime; fixing one does not fix the other.
- **Confidence / verification:** High for the absent release guarantee. No claim that fully consumed successful JSON requests leak, or that every interrupted response permanently consumes a pool slot. No runtime or network probe was performed.

### C3 [SEV: med] The REST boundary exposes incompatible failure shapes to the REPL

- **File:** consortium/client/client_rest_api.py:101-140, 831-870, 900-934; consortium/client/exceptions/rest_api_exceptions.py:8-55; consortium/client/client.py:126-142; consortium/client/repl_interface/base_interpreter.py:292-354.
- **Category:** error-handling
- **What:** The login path indexes token_type before checking the response shape or status, so a JSON error document can raise KeyError instead of InvalidServerRestAPILoginResponseError. The shared JSON reader converts invalid JSON to None on success as well as failure, allowing malformed successful responses through as normal results. Error decoding validates only the outer dictionary, then indexes an arbitrary non-None error value. Request transport failures also remain native exceptions, while startup expects BaseClientSessionError and the REPL treats most other exceptions as fatal. RestAPIConnectionError is an authentication subclass with a login-only message, so it cannot cleanly represent failures during ordinary requests.
- **Failure scenario:** A JSON 503 login response with no token_type escapes startup's expected error handling. An ordinary HTTP error body such as {"error":"upstream unavailable"} raises TypeError instead of RestAPIOperationError, reaching BaseInterpreter's generic fatal path. A 200 HTML response becomes None and fails later in an interpreter that expects collection data, distancing the error from its URL/status. A native total-request TimeoutError likewise falls outside the REPL's ClientConnectionError recovery branch.
- **Fix:** Define a small transport/protocol failure contract at the REST boundary. Preserve HTTP status and useful server errors even when the error envelope is malformed; validate login and success responses separately, allowing empty success only where the endpoint contract permits it. Normalize expected connection/timeouts to a transport error and malformed responses to a protocol error, retaining their causes. Let Client and BaseInterpreter make the recovery decision using these client-level errors; leave cancellation unwrapped. This needs a few shared helpers and focused models, not validation machinery in every endpoint wrapper.
- **Confidence / verification:** High for JSON branch behavior and exception routing. Timeout behavior is stated specifically for a native TimeoutError, not all aiohttp timeout subclasses. Server or intermediary failure frequency was not measured, and no endpoint response schema was audited server-side.

### C4 [SEV: med] Generic diagnostics serialize credentials and authentication responses

- **File:** consortium/client/client_rest_api.py:83-90, 165-190, 872-898, 924-930; consortium/client/client_websockets_events_api.py:275-285; consortium/client/start_client.py:66-72, 109-126.
- **Category:** info-leak
- **What:** RestAPI.__repr__ includes the literal password. The common HTTP logger emits every decoded response body, including the ticket returned by issue_websocket_ticket. That request happens during ordinary session setup, and debug configuration enables output to stdout and optionally a file. The separate login() wrapper would also log its access-token response if used, though connect() does not use that wrapper. This makes safe diagnostics depend on every current and future authentication endpoint avoiding the shared helper or remembering an exception to its behavior.
- **Failure scenario:** Start the client with debug logging and connect normally. The ticket response is logged before it is handed to the websocket handshake; a failed handshake can leave the logged ticket unused until server expiry. Independently, including repr(rest_api) in a diagnostic exposes the reusable password. Tickets are short-lived and single-use, so the password representation is the more durable credential exposure; no active exploit or existing caller of login() is asserted.
- **Fix:** Redact the password from repr and introduce explicit redaction or suppression of sensitive response fields at the common logging boundary. Prefer method, endpoint, status and request timing as routine transport diagnostics, with body logging controlled deliberately. Keep login/ticket credentials out of any opt-in body log as well. Do not distribute ad hoc redaction responsibilities across interpreters and commands.
- **Confidence / verification:** High for password representation and the normal ticket logging path. Logging is conditional on DEBUG being enabled. The authentication implementation's one-use/expiry semantics bound the ticket risk, but do not remove the diagnostic design cost.

## Original design notes (historical)

- **Use an explicit composition root for session ownership.** The module-global ClientSessionsService is captured by Client (`client_singletons.py:1-3`, `client.py:65-69`) and separately by BaseInterpreter (`base_interpreter.py:54`, 319-345). This creates hidden shared state and requires global replacement to construct isolated clients. Build the service at startup and pass it through Client and the interpreter runtime/context introduced in A1. A service-level close-all operation would give the application one shutdown boundary; `_start_client()` currently only awaits `Client.run()` (`start_client.py:128`), and `Client.run()` has no final cleanup boundary (`client.py:275-338`). Normal exit command behavior is excluded, so this note does not claim that the existing exit command fails to clean up.

- **Move file loading out of imported configuration constants.** Importing `client_config` opens and parses release.json (`client_config.py:14-18`) before startup can report configuration errors. `_start_client()` separately duplicates JSON loading/validation and catches file/schema errors but not invalid JSON or a non-object root (`start_client.py:31-55, 63-91`). An explicit loader producing validated startup settings, aliases and release metadata would make initialization order and diagnostics predictable. Pass the resulting values into the client rather than having utility imports perform disk I/O. No files under data were opened during this review.

- **Keep endpoint wrappers thin, strengthen shared contracts first.** Central `_make_api_request`, `_check_for_api_error_response` and `_stream_download_response` are useful existing seams. Address C1-C3 there before generating the client or splitting it by resource family. Endpoint declarations currently have a few inconsistencies that illustrate drift: get_agent_by_agent_id advertises a list (`client_rest_api.py:448-453`), and authentication checks are applied by repeated decorators while asset read/download methods omit them (`599-649`). This is not an authorization finding: server enforcement remains authoritative, and public asset behavior was not reviewed. Clarify the local contract and use a typed, signature-preserving authentication wrapper; `_requires_authentication` currently erases callable signatures (`40-52`).

- **Separate rendering from asynchronous operation lifetime.** `with_spinner` creates a countdown with a parameter named timeout but does not time out the wrapped operation (`ui_utils.py:11-30`). A connection can include REST login, ticket acquisition and websocket connection, so a fixed ten-second countdown cannot describe its whole lifetime. An elapsed-time spinner or a countdown supplied by the actual operation's deadline would have a clear contract. Keep timeout policy at the connection/request boundary, and await owned task cancellation before ending the display scope. Central printer/formatter functions remain useful; inject a console when isolated rendering is needed rather than adding more module-global consoles (`printer_utils.py:4-5`, `formatter_utils.py:31-44`).

- **Avoid pulling implementation-private formatting across architectural layers.** Client validation rendering imports `_format_validation_error_location` from the framework's private core (`formatter_utils.py:8, 22`) while explicitly trying to stay independent of server formatting. If shared formatting is retained, give it a small neutral public utility home; otherwise keep a tiny local implementation. This is an incremental dependency improvement, not a reason to introduce another service.

## Original review notes (2026-10-02)

All 17 primary files were read. No files under consortium/client/commands were read, including registration modules. No component, documentation, script, data or test_agents directory was inspected, and no files outside the project were read. The operating system paths mentioned by environment_utils were reviewed as source strings only; their files were not accessed. Existing A/B lifecycle and event findings were cross-referenced rather than repeated. Minor formatter behavior and container-detection policy were not elevated above the requested infrastructure design focus.

Static review only. No tests, lint, runtime probes, network requests, dependency installation, application edits or git commits were performed. Counts: high 0, med 4, low 0.
