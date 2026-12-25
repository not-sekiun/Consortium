# Protocol Reference

Reference for the `consortium.provider.v1` protobuf contract defined in
`proto/consortium/provider/v1/generator_provider.proto`. Field numbers correspond to
protobuf tag numbers.

## Control stream envelopes

`ProviderControl.Connect` exchanges two `oneof` envelope types: `ProviderEvent` (provider
to server) and `ServerCommand` (server to provider). Messages on a single stream arrive in
send order, while messages across separate HTTP/2 streams (such as `UploadPayload` and
`Connect`) have no relative ordering guarantee. Commands and events for concurrent builds and
listeners are multiplexed on the same control stream and correlated by identifier.

### `ProviderEvent` (provider to server)

| No. | Field                          | Message fields |
|----:|--------------------------------|----------------|
| 1   | `hello`                        | 1 `provider_name`, 2 `protocol_version` |
| 2   | `heartbeat`                    | None |
| 3   | `register_template`            | 1 `request_id`, 2 `label`, 3 `name`, 4 `description`, 5 `version`, 6 `compatible_framework_version`, 7 `authors[]`, 8 `agent_type`, 9 `compatible_listener_types[]`, 10 `options[]`, 11 `build_steps[]` (1 `name`, 2 `description`) |
| 4   | `unregister_template`          | 1 `label` |
| 5   | `start_build_ack`              | 1 `build_id`, 2 `accepted`, 3 `error_message` |
| 6   | `stop_build_ack`               | 1 `build_id`, 2 `accepted`, 3 `error_message` |
| 7   | `build_step_update`            | 1 `build_id`, 2 `step_name`, 3 `state`, 4 `error_message` |
| 8   | `build_log_entry`              | 1 `build_id`, 2 `type`, 3 `message` |
| 9   | `build_progress`               | 1 `build_id`, 2 `percent_complete`, 3 `message` |
| 10  | `build_finished`               | 1 `build_id`, 2 `success`, 3 `error_message` |
| 11  | `register_listener_template`   | 1 `request_id`, 2 `label`, 3 `name`, 4 `description`, 5 `version`, 6 `compatible_framework_version`, 7 `authors[]`, 8 `listener_type`, 9 `options[]` |
| 12  | `unregister_listener_template` | 1 `label` |
| 13  | `start_listener_ack`           | 1 `run_id`, 2 `accepted`, 3 `error_message`, 4 `endpoint` |
| 14  | `stop_listener_ack`            | 1 `run_id`, 2 `accepted`, 3 `error_message` |
| 15  | `listener_log_entry`           | 1 `run_id`, 2 `type`, 3 `message` |
| 16  | `listener_finished`            | 1 `run_id`, 2 `success`, 3 `error_message` |

### `ServerCommand` (server to provider)

| No. | Field                 | Message fields | Expected response |
|----:|-----------------------|----------------|-------------------|
| 1   | `welcome`             | 1 `session_id`, 2 `heartbeat_timeout_seconds` | None |
| 2   | `registration_result` | 1 `request_id`, 2 `accepted`, 3 `error_message` | None |
| 3   | `start_build`         | 1 `build_id`, 2 `template_label`, 3 `payload_id`, 4 `parameters{}` | `start_build_ack` |
| 4   | `stop_build`          | 1 `build_id` | `stop_build_ack` |
| 5   | `cancel_build`        | 1 `build_id` | None |
| 6   | `start_listener`      | 1 `run_id`, 2 `template_label`, 3 `parameters{}` | `start_listener_ack` |
| 7   | `stop_listener`       | 1 `run_id` | `stop_listener_ack` |
| 8   | `cancel_listener`     | 1 `run_id` | None |

## Identifiers

| Identifier   | Issued by | Scope |
|--------------|-----------|-------|
| `session_id` | Server    | One `ProviderControl.Connect` session; regenerated on each reconnect. |
| `request_id` | Provider  | One template registration request; echoed in `RegistrationResult`. |
| `build_id`   | Server    | One remote agent generator build run. |
| `payload_id` | Server    | Reserved payload identifier for a single build run. |
| `run_id`     | Server    | One remote listener run; authorizes `ListenerBridge` calls for that run. |
| `agent_id`   | Server    | Registered agent identifier; persists across listener restarts. |

## Bridge messages

| Message                     | Fields |
|-----------------------------|--------|
| `UploadPayloadRequest`      | One of 1 `header`, 2 `chunk` |
| `UploadPayloadHeader`       | 1 `session_id`, 2 `build_id`, 3 `payload_id`, 4 `name`, 5 `description`, 6 `archive_format`, 7 `sha256_hex`, 8 `payload_data` |
| `UploadPayloadResponse`     | 1 `bytes_received` |
| `RegisterAgentRequest`      | 1 `run_id`, 2 `message_json` |
| `RegisterAgentResponse`     | 1 `agent_id` |
| `GetNextTaskMessageRequest` | 1 `run_id`, 2 `agent_id`, 3 `timeout_seconds` |
| `TaskMessagePart`           | One of 1 `header` (1 `message_json`, 2 `payload`), 2 `chunk` |
| `SubmitTaskOutputRequest`   | One of 1 `header`, 2 `chunk` |
| `SubmitTaskOutputHeader`    | 1 `run_id`, 2 `agent_id`, 3 `message_json`, 4 `payload` |
| `AgentPayload`              | 1 `filename`, 2 `content_type` |
| `SubmitTaskOutputResponse`  | None |

## Options and values

| Message                        | Fields |
|--------------------------------|--------|
| `OptionSpec`                   | 1 `name`, 2 `description`, 3 `required`, and one of 4 `single_value`, 5 `list_value`, 6 `choice_value`, 7 `toggleable_choices_value`, 8 `dictionary_value` |
| `SingleValueOption`            | 1 `default_value`, 2 `constraints` |
| `ListValueOption`              | 1 `default_value`, 2 `constraints`, 3 `allow_duplicates`, 4 `minimum_elements`, 5 `maximum_elements` |
| `ChoiceValueOption`            | 1 `default_value`, 2 `available_values[]` |
| `ToggleableChoicesValueOption` | 1 `default_value{}`, 2 `available_values[]` |
| `DictionaryValueOption`        | 1 `default_value`, 2 `key_regex`, 3 `value_type`, 4 `value_regex` |
| `PrimitiveConstraints`         | 1 `value_type`, 2 `minimum_length`, 3 `maximum_length`, 4 `regex`, 5 `greater_than`, 6 `less_than`, 7 `greater_than_or_equal_to`, 8 `less_than_or_equal_to` |
| `OptionValue`                  | One of 1 `primitive`, 2 `list`, 3 `map` |
| `Primitive`                    | One of 1 `string_value`, 2 `integer_value`, 3 `float_value`, 4 `boolean_value` |
| `PrimitiveList`                | 1 `values[]` |
| `PrimitiveMap`                 | 1 `values{}` |

## Enums

| No. | `BuildStepState` (`BUILD_STEP_STATE_...`) | `LogEntryType` (`LOG_ENTRY_TYPE_...`) | `ValueType` (`VALUE_TYPE_...`) |
|----:|---------------|---------------|-------------------------|
| 0   | `UNSPECIFIED` | `UNSPECIFIED` | `UNSPECIFIED` (any type) |
| 1   | `RUNNING`     | `INFO`        | `STRING`                |
| 2   | `COMPLETED`   | `SUCCESS`     | `INTEGER`               |
| 3   | `ERRORED`     | `WARNING`     | `FLOAT`                 |
| 4   |               | `FAILURE`     | `BOOLEAN`               |
| 5   |               | `ERROR`       |                         |
| 6   |               | `ARTIFACT`    |                         |

Unrecognized `BuildStepState` values are ignored. Unrecognized `LogEntryType` values are
recorded as `INFO`.

## Status codes

When `server.grpc.auth.mode` is `token`, any RPC without a valid
`authorization: Bearer <token>` header fails with `UNAUTHENTICATED`. When `auth.mode` is
`mtls`, a missing or untrusted client certificate causes the TLS handshake to fail, which
gRPC clients typically report as `UNAVAILABLE`.

### `Connect`

Any termination status on `ProviderControl.Connect` ends the session and all active builds
and listener runs associated with it.

| Status                | Cause |
|-----------------------|-------|
| `OK`                  | The provider closed its write side of the stream cleanly. |
| `FAILED_PRECONDITION` | The first event was not `ProviderHello`, a duplicate `ProviderHello` was sent, or the major `protocol_version` is unsupported. |
| `DEADLINE_EXCEEDED`   | No `ProviderEvent` was received within `heartbeat_timeout_seconds`. |
| `NOT_FOUND`           | `UnregisterTemplate` named an agent template label not registered by this session. |
| `UNIMPLEMENTED`       | An empty or unrecognized `ProviderEvent` was received. |
| `UNAVAILABLE`         | The server is unreachable or shutting down. Reconnect after backing off. |

Invalid template registrations do not terminate `Connect`; inspect `RegistrationResult`.

### `UploadPayload`

| Status                | Cause | Retryable |
|-----------------------|-------|-----------|
| `INVALID_ARGUMENT`    | First message was not `UploadPayloadHeader`, a subsequent message was not `chunk`, `payload_data` could not be converted, or the archive format/content is invalid. | Only after correcting the request |
| `PERMISSION_DENIED`   | No active build matches `session_id`, `build_id`, and `payload_id`. | No |
| `RESOURCE_EXHAUSTED`  | Total payload exceeds `max_payload_bytes`, or a single gRPC message exceeds 4 MiB. | Only with smaller content or chunks |
| `DATA_LOSS`           | Uploaded content does not match `sha256_hex`. | Yes |
| `ALREADY_EXISTS`      | A payload has already been uploaded for this build. | No |
| `FAILED_PRECONDITION` | The build's agent template was unregistered. | No |
| `DEADLINE_EXCEEDED`   | Pause between incoming stream messages exceeded `heartbeat_timeout_seconds`. | Yes |
| `INTERNAL`            | The server failed to persist the payload (check server logs for details). | Yes |

### `ListenerBridge`

| Status               | Cause |
|----------------------|-------|
| `PERMISSION_DENIED`  | No active listener run matches `run_id`, or the run ended while the RPC was in flight. |
| `INVALID_ARGUMENT`   | `message_json` failed validation, `timeout_seconds` is negative or NaN, or `SubmitTaskOutput` sent messages out of order (including chunks without `payload` in the header). |
| `NOT_FOUND`          | The listener has no agent with `agent_id`, or the agent has no running task matching `task_id`. |
| `RESOURCE_EXHAUSTED` | Task output binary payload exceeds `max_payload_bytes`, or a single gRPC message exceeds 4 MiB. |
| `DEADLINE_EXCEEDED`  | Pause between incoming `SubmitTaskOutput` messages exceeded `heartbeat_timeout_seconds`. |

## Limits and timeouts

| Limit                                    | Default    | Configuration setting |
|------------------------------------------|------------|-----------------------|
| Control stream idle timeout              | 30 seconds | `server.grpc.heartbeat_timeout_seconds` |
| Inter-message timeout on upload streams  | 30 seconds | `server.grpc.heartbeat_timeout_seconds` |
| Maximum payload or task output size      | 512 MiB    | `server.grpc.max_payload_bytes` |
| Maximum single gRPC message size         | 4 MiB      | Fixed (gRPC default) |
| Start acknowledgement timeout            | 10 seconds | Fixed |
| Stop acknowledgement timeout             | 30 seconds | Fixed |
