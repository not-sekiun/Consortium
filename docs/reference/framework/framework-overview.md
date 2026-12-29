# Framework Overview

`consortium.framework` holds the base classes and helpers for building extensions:
listeners, agents, agent handlers, plugins and event hooks. For guides, see the
[Framework API](../../framework-api/framework-api-overview.md) section.

| Page | Contents |
|---|---|
| [Agents](agents-reference.md) | Agent templates, handlers, generators, capabilities, capability references and the messages agents exchange with listeners |
| [Channels](channels-reference.md) | Channel specs and open channels, typed message queues between server-side code and an attached client |
| [Crypto](crypto-reference.md) | Encryption, signing, key and certificate generation, and pipelines that pack and unpack bytes |
| [Event Hooks](event-hooks-reference.md) | Event hooks, which react to server events |
| [Event Logger](event-logger-reference.md) | `EventLogger`, the structured event log every runnable writes to, and the records read back from it |
| [Framework Types](framework-types-reference.md) | Shared type aliases such as `JSON` and `Primitive` |
| [Listeners](listeners-reference.md) | Listener templates and listeners |
| [Options](options-reference.md) | The option classes templates and capabilities declare their inputs with |
| [Plugins](plugins-reference.md) | Plugins, long-running server extensions |
| [Runnables](runnables-reference.md) | The status and lifecycle phases that listeners, agent generators and plugins share |
| [Utilities](utilities-reference.md) | Helpers for files, paths, containers, networking and strings |
| Framework Exceptions | Errors the framework raises at your extension |
| Signal Exceptions | Errors your extension raises to the framework |

## Exceptions

The framework has two exception packages, one for each direction an error travels:

| Package | Base class | Who raises it |
|---|---|---|
| `consortium.framework.signal_exceptions` | [`BaseSignalException`][consortium.framework.signal_exceptions.base_signal_exception.BaseSignalException] | Your extension, from a lifecycle or validation hook, to tell the framework an operation failed |
| `consortium.framework.framework_exceptions` | [`BaseFrameworkError`][consortium.framework.framework_exceptions.base_framework_exception.BaseFrameworkError] | The framework, when an operation on a framework primitive cannot be performed |

Both packages re-export every class they define, so you can import from the package
directly:

```python
from consortium.framework.signal_exceptions import ListenerStartError
from consortium.framework.framework_exceptions import ListenerAlreadyRunningError
```

### Same name, opposite direction

Several classes have the same name in both packages, for example `ListenerStartError`,
`PluginStopError` and `OptionValueValidationError`. They are different exceptions:

- The signal exception is the one you raise. Raising
  `signal_exceptions.ListenerStartError` from `on_started()` refuses the start.
- The framework error is the one you catch. The framework reports that refusal to whoever
  started the listener by raising `framework_exceptions.ListenerStartError`.

Import them from their package by name, or import the module and qualify the name when a
file needs both.

### The shared contract

Every framework error carries:

- **`code`**: a stable, machine-readable string such as `LISTENER_ALREADY_RUNNING_ERROR`,
  declared on the class. It is the part of an error to branch on. The REST API returns the
  same `code` to clients.
- **`message`**: a human-readable description, set when the error is raised.
- **`detail`**: optional structured context, or `None`, set when the error is raised.

Signal exceptions carry `message` and `detail` but no `code`. Build one from an existing
exception with `from_exception` or `from_exceptions`.

The reference pages show each error's `code` only, because `message` and `detail` have no
value until an error is raised.

Services pass framework errors through unchanged, so calling a service can raise the
framework errors documented here. See the [services
overview](../services/services-overview.md#exceptions) for what services raise
themselves.
