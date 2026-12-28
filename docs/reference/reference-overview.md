# Reference Overview

This reference covers Consortium's public Python APIs. The documentation build
generates signatures and API descriptions from the source code and its docstrings.

## Python Client (`consortium.api`)

The [Python Client](api/python-client-overview.md) section documents the typed async client
package located at `consortium/api`, including `RestAPI`, `WebsocketsEventsAPI`, shared
Pydantic wire models and enums, and the `ConsortiumAPIError` client exception hierarchy.
For a guided introduction with usage examples, see the
[Python Client guide](../server-api/python-client/python-client-overview.md).

## Framework

The [Framework](framework/framework-overview.md) section documents the framework
primitives located at `consortium/framework`. These are the base classes, options, and
types that user created extensions (listeners, agents, agent handlers, plugins, and event
hooks) are built on top of. If you are extending Consortium by writing your own extension,
this is the API you compose against. For a guided walkthrough of building extensions, see the
[Framework API](../framework-api/framework-api-overview.md) section.

## Services

The [Services](services/services-overview.md) section documents the services
available to extensions through `self.services`. The overview lists which objects
receive additional services alongside the shared ones. The services are described as
protocols in `consortium/framework/services`, and the objects they return in
`consortium/framework/objects`.

## Exceptions

Exceptions are documented with the domain that defines them:

- [Framework exceptions](framework/framework-overview.md#exceptions): the signal
  exceptions an extension raises from its hooks, and the framework errors the framework
  raises at it.
- [Service exceptions](services/services-overview.md#exceptions): the errors services
  raise, and the object errors they pass through.
- [Python client exceptions](api/exceptions-reference.md): the errors `RestAPI` and
  `WebsocketsEventsAPI` raise.
