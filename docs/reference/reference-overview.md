# Reference Overview

This reference documents Consortium's Python APIs. It is generated directly from the
source code and its docstrings, so it always reflects the current state of the codebase.
It is split into four sections, each covering a different layer of the system.

## Python Client (`consortium.api`)

The [Python Client](api/rest-api-reference.md) section documents the typed async client
package located at `consortium/api`, including `RestAPI`, `WebsocketsEventsAPI`, shared
Pydantic wire models and enums, and the `ConsortiumAPIError` client exception hierarchy.
For a guided introduction with usage examples, see the
[Python Client guide](../server-api/python-client.md).

## Framework

The [Framework](framework/agents-reference.md) section documents the framework
primitives located at `consortium/framework`. These are the base classes, options, and
types that user created extensions (listeners, agents, plugins, and event hooks) are
built on top of. If you are extending Consortium by writing your own extension, this is
the API you compose against. For a guided walkthrough of building extensions, see the
[Framework API](../framework-api/listeners/listeners-overview.md) section.

## Services

The [Services](services/agents-service-reference.md) section documents the services
layer located at `consortium/server/services`. Services operate on the framework
primitives and are how the REST API and other parts of the system act on them. Each
service exposes the business logic for a particular area of the framework, such as
listeners, agents, payloads, or user accounts.

## Exceptions

The [Exceptions](exceptions/exceptions-overview.md) section documents the four internal
exception families raised across Consortium—framework exceptions raised by the framework
primitives, object exceptions raised by the server's primitive objects, infrastructure
exceptions raised when loading configuration or accessing the database, and service
exceptions raised by the services—alongside framework signal exceptions raised by
extension hooks and the REST API exception wrappers that map internal errors to HTTP
responses. Config loading errors derive from `BaseConfigLoadError`, while database errors
derive from `BaseDatabaseError`; both share `BaseInfrastructureError`. Services translate
database errors into service errors, for example `BaseDatabaseError` into
`UserAccountsDatabaseError`. The overview explains the common contract every internal
exception shares (its `code`, `message`, and `detail`), why only the `code` is shown in
the internal exception reference pages, and how the families relate to one another and to
the signal and API exception hierarchies.
