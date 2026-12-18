# Reference Overview

This reference documents Consortium's Python APIs. It is generated directly from the
source code and its docstrings, so it always reflects the current state of the codebase.
It is split into three sections, each covering a different layer of the system.

## Python Client (`consortium.api`)

The [Python Client](api/python-client-overview.md) section documents the typed async client
package located at `consortium/api`, including `RestAPI`, `WebsocketsEventsAPI`, shared
Pydantic wire models and enums, and the `ConsortiumAPIError` client exception hierarchy.
For a guided introduction with usage examples, see the
[Python Client guide](../server-api/python-client.md).

## Framework

The [Framework](framework/framework-overview.md) section documents the framework
primitives located at `consortium/framework`. These are the base classes, options, and
types that user created extensions (listeners, agents, plugins, and event hooks) are
built on top of. If you are extending Consortium by writing your own extension, this is
the API you compose against. For a guided walkthrough of building extensions, see the
[Framework API](../framework-api/listeners/listeners-overview.md) section.

## Services

The [Services](services/services-overview.md) section documents the services
layer located at `consortium/server/services`. Services operate on the framework
primitives and are how the REST API and other parts of the system act on them. Each
service exposes the business logic for a particular area of the framework, such as
listeners, agents, payloads, or user accounts.

## Exceptions

Exceptions are documented with the domain that defines them:

- [Framework exceptions](framework/framework-overview.md#exceptions): the signal
  exceptions an extension raises from its hooks, and the framework errors the framework
  raises at it.
- [Service exceptions](services/services-overview.md#exceptions): the errors services
  raise, and the object errors they pass through.
- [Python client exceptions](api/exceptions-reference.md): the errors `RestAPI` and
  `WebsocketsEventsAPI` raise.
