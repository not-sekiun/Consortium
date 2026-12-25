# Registering Templates

After receiving `Welcome`, a provider registers its agent templates, listener templates, or
both on the `ProviderControl.Connect` stream. Templates are scoped to the active session and
must be registered again after reconnecting.

The server replies to every `RegisterTemplate` and `RegisterListenerTemplate` event with a
`RegistrationResult` echoing the caller's `request_id`. If validation fails, `accepted` is
`false` and `error_message` describes the reason. A rejected registration does not terminate
the session.

## Template fields

`RegisterTemplate` registers an agent template and `RegisterListenerTemplate` registers a
listener template.

| Field                          | Agent | Listener | Description and validation rules |
|--------------------------------|:-----:|:--------:|----------------------------------|
| `request_id`                   | Yes   | Yes      | Caller-chosen correlation string echoed in `RegistrationResult`. |
| `label`                        | Yes   | Yes      | Unique identifier across all templates of the same kind (including extensions). Must contain only ASCII letters, digits, `.`, `_`, and `-`, and must start and end with a letter or digit. |
| `name`, `description`          | Yes   | Yes      | Display metadata shown to operators. Defaults to `label` when `name` is empty. |
| `version`                      | Yes   | Yes      | Optional PEP 440 version string (for example, `1.2.0`). |
| `compatible_framework_version` | Yes   | Yes      | Optional PEP 440 version specifier (for example, `>=0.1.0a1`). Rejected if the server's framework version does not match. |
| `authors`                      | Yes   | Yes      | Author list displayed to operators. |
| `agent_type`                   | Yes   | No       | Type name of an [agent handler](../../framework-api/agents/building-an-agent-profile/agent-handler.md) loaded on the server. |
| `compatible_listener_types`    | Yes   | No       | Listener types compatible with agents built by this template. |
| `build_steps`                  | Yes   | No       | Named build steps (`BuildStepSpec`) reported during a build. Each step name must be unique within the template. |
| `listener_type`                | No    | Yes      | Required protocol identifier spoken between the listener and agents (for example, `http_consortium`). |
| `options`                      | Yes   | Yes      | Configurable parameters (`OptionSpec`) validated by the server before starting a run. |

Keep `label` stable across provider restarts and upgrades. Existing generators and listeners
rebind to their template by `label` when a provider reconnects.

## Unregistering templates

Send `UnregisterTemplate` or `UnregisterListenerTemplate` with a template's `label` to
remove it while keeping the session open. Active builds and listeners continue running, but
an active build cannot upload a payload after its agent template is unregistered.

!!! warning
    Only send `UnregisterTemplate` for agent template labels that were accepted during the
    current session. Sending an unknown agent template label terminates the session with
    `NOT_FOUND`. `UnregisterListenerTemplate` ignores unknown labels.

## Option specifications

Each `OptionSpec` defines a `name`, a `description`, a `required` flag, and one option type
in its `type` oneof. The server validates operator-supplied parameter values against these
specifications before sending `StartBuild` or `StartListener`.

| `OptionSpec` type          | Value shape                         | Validation constraints | Wire representation in `OptionValue` |
|----------------------------|-------------------------------------|------------------------|--------------------------------------|
| `single_value`             | Scalar value                        | `constraints` (`PrimitiveConstraints`) | `primitive` |
| `list_value`               | Ordered list of scalars             | Per-element `constraints`, `allow_duplicates`, `minimum_elements`, `maximum_elements` | `list` |
| `choice_value`             | Single selection from `available_values` | Must match an entry in `available_values` | `primitive` |
| `toggleable_choices_value` | Boolean map over `available_values` | Keys must be in `available_values` | `map` (boolean values) |
| `dictionary_value`         | String-keyed map of scalars         | `key_regex`, `value_type`, `value_regex` | `map` |

`PrimitiveConstraints` supports `value_type` (`STRING`, `INTEGER`, `FLOAT`, `BOOLEAN`, or
`UNSPECIFIED` for any type), string bounds (`minimum_length`, `maximum_length`, `regex`),
and numeric bounds (`greater_than`, `less_than`, `greater_than_or_equal_to`,
`less_than_or_equal_to`).

Set `default_value` to pre-populate an option in clients. When calling the REST API
directly, required options must still be supplied explicitly even if a default is defined;
optional options fall back to their default when omitted.

```python title="Defining an integer port option"
pb2.OptionSpec(
    name="port",
    description="TCP port that agents connect to.",
    required=True,
    single_value=pb2.SingleValueOption(
        default_value=pb2.Primitive(integer_value=4444),
        constraints=pb2.PrimitiveConstraints(
            value_type=pb2.VALUE_TYPE_INTEGER,
            greater_than_or_equal_to=1,
            less_than_or_equal_to=65535,
        ),
    ),
)
```

## Reading parameter values

`StartBuild` and `StartListener` deliver validated parameter values in `parameters`, a map
from option name to `OptionValue`:

```text
parameters["port"]
  `-- OptionValue
        |-- primitive  -> Primitive
        |-- list       -> PrimitiveList.values[]   -> Primitive
        `-- map        -> PrimitiveMap.values[key] -> Primitive
                                                        |-- string_value
                                                        |-- integer_value  (int64)
                                                        |-- float_value    (double)
                                                        `-- boolean_value
```

```python
port = start.parameters["port"].primitive.integer_value
```

Keep the following rules in mind when decoding `parameters`:

- Each `Primitive` field matches the option's configured `value_type`. For example, a float
  option always arrives in `float_value`, even when the operator entered an integer such as
  `5`.
- Optional parameters with no value are omitted from `parameters`. Check membership with
  `if "note" in start.parameters` before indexing, because accessing a missing protobuf map
  key in Python creates an empty message.
- Integers outside the signed 64-bit range cannot be serialized into `int64`. If an operator
  supplies one, the server fails the start before sending the command.
- The server validates each option independently. If a combination of parameter values is
  invalid, refuse the start in `StartBuildAck` or `StartListenerAck` with `accepted=False`
  and an explanatory `error_message`.
