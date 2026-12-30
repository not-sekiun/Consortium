# Services Overview

Services are how an extension acts on the server: starting listeners, tasking agents,
reading assets, emitting events and so on. Each page documents one service.

To find the right service by what you want to do, see
[Working with Services](../../framework-api/working-with-services.md). For worked
examples that combine several services, see
[Tutorials](../../framework-api/tutorials/tutorials-overview.md).

`consortium.framework.services` describes the services as protocols, which the server
implements. Your extension uses them through `self.services` and never creates one.
Import a protocol to name a service in a type hint, for example in a helper function:

```python
from consortium.framework.objects import AssetProtocol
from consortium.framework.services import ExtensionServicesProtocol


def find_asset(services: ExtensionServicesProtocol, name: str) -> AssetProtocol | None:
    for asset in services.assets.get_all():
        if asset.name == name:
            return asset
    return None
```

`consortium.framework.objects` has the [objects](objects-reference.md) that services
return and accept, such as agents, tasks and assets. An extension does not need to import
anything from `consortium.server`.

The server binds `self.services` before it calls the object's `__init__`. Every
extension receives the shared services in
[`ExtensionServicesProtocol`](extension-services-reference.md). Two of them are scoped to
the extension by its label: [`extension_app`](extension-app-service-reference.md)
and [`extension_database`](../../framework-api/persisting-extension-data.md). Some
objects receive one additional service scoped to their work.

| Object | Type of `self.services` | Additional attribute |
|---|---|---|
| Listener | `ListenerServicesProtocol` | [`connected_agents`](connected-agents-service-reference.md) |
| Agent generator and its build steps | `AgentGeneratorServicesProtocol` | [`agent_templates_payloads`](agent-templates-payloads-service-reference.md) |
| Agent capability | `AgentCapabilityServicesProtocol` | [`agent_file_manager`](agent-file-manager-service-reference.md) |

Plugins, event hooks, templates and agent handlers receive the shared services only.
The server keeps extension loading and unloading internal.

## Exceptions

Calling a service can raise three families of exception:

| Family | Base class | Raised when |
|---|---|---|
| Service exceptions | [`BaseServiceError`][consortium.framework.service_exceptions.base_service_exception.BaseServiceError] | A service rejects the operation, for example a missing resource or a duplicate name |
| Object exceptions | [`BaseObjectError`][consortium.framework.object_exceptions.base_object_exception.BaseObjectError] | A server object a service works on fails, for example an agent rejecting a tasking or a repository file that cannot be read |
| Framework errors | [`BaseFrameworkError`][consortium.framework.framework_exceptions.base_framework_exception.BaseFrameworkError] | An operation on a framework primitive fails, for example starting a listener that is already running |

Services raise service exceptions themselves and pass object exceptions and framework
errors through unchanged. Framework errors are documented with the framework (see the
[framework overview](../framework/framework-overview.md#exceptions)). The three base
classes are independent, so catch the family you expect, or each base, to handle every
case.

Every exception can be imported from the package of its family:

```python
from consortium.framework.object_exceptions import AgentTypeResolutionError
from consortium.framework.service_exceptions import AgentNotFoundError
```

Errors from the database are never raised as is: a service converts them into one of its
own service exceptions, for example `UserAccountsDatabaseError`.

### The shared contract

Every exception in these families carries:

- **`code`**: a stable, machine-readable string such as `AGENT_NOT_FOUND_ERROR`, declared
  on the class. It is the part of an error to branch on. The REST API returns the same
  `code` to clients.
- **`message`**: a human-readable description, set when the error is raised.
- **`detail`**: optional structured context, or `None`, set when the error is raised.

The reference pages show each error's `code` only, because `message` and `detail` have no
value until an error is raised.
