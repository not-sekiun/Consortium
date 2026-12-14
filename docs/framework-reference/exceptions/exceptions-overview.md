# Exceptions Overview

Consortium raises typed exceptions internally rather than returning error codes or ad hoc
strings. These exceptions are split into four families, each rooted at its own common
base error:

- **Framework exceptions** ([`BaseFrameworkError`][consortium.framework._core.framework_exceptions.base_framework_exception.BaseFrameworkError]),
  located at `consortium/framework/_core/framework_exceptions`. Raised by the framework
  primitives (agents, listeners, plugins, event hooks, agent generators, and their
  supporting types) as they are configured, created, and operated on.
- **Object exceptions** ([`BaseObjectError`][consortium.server.exceptions.object_exceptions.base_object_exception.BaseObjectError]),
  located at `consortium/server/exceptions/object_exceptions`. Raised by the server's
  primitive objects (such as agents and repository resources) that live in the server but
  are not framework primitives.
- **Infrastructure exceptions** ([`BaseInfrastructureError`][consortium.server.exceptions.infrastructure_exceptions.base_infrastructure_exception.BaseInfrastructureError]),
  located at `consortium/server/exceptions/infrastructure_exceptions`. Includes config
  loading errors rooted at `BaseConfigLoadError` (`ServerConfigLoadError` and
  `LoggingConfigLoadError`) and database errors rooted at `BaseDatabaseError`, including
  constraint violations reported as `DatabaseIntegrityError`.
- **Service exceptions** ([`BaseServiceError`][consortium.server.exceptions.service_exceptions.base_service_exception.BaseServiceError]),
  located at `consortium/server/exceptions/service_exceptions`. Raised by the services
  that orchestrate the framework primitives and objects on behalf of the REST API.

Alongside those four internal error families, two boundary exception hierarchies are also
documented in this section:

- **Signal exceptions** ([`BaseSignalException`][consortium.framework.signal_exceptions.base_signal_exception.BaseSignalException]),
  located at `consortium/framework/signal_exceptions`. Raised by extension authors from
  lifecycle and validation hooks (such as `on_setup`, `on_start`, `on_launch`, or option
  validators) to signal recoverable failures back to the framework. Signal exceptions
  carry `message` and `detail` (without a wire `code`) and provide `from_exception` /
  `from_exceptions` constructors.
- **API exceptions** ([`BaseAPIError`][consortium.server.exceptions.api_exceptions.base_api_exception.BaseAPIError]),
  located at `consortium/server/exceptions/api_exceptions`. HTTP exception wrappers raised
  at the REST API boundary. Each subclass carries an HTTP `status_code` and error `code`
  alongside per-instance `message`, `detail`, and optional `headers`.

## The shared contract: `code`, `message`, `detail`

Every exception in all four families, whichever base it derives from, carries the same
three public attributes:

- **`code`**: a stable, machine-readable string in `SCREAMING_SNAKE_CASE` that uniquely
  identifies the kind of error (for example `AGENT_NOT_FOUND_ERROR`). It is declared as a
  class attribute and is the one part of an exception that callers can rely on without
  depending on the concrete exception class.
- **`message`**: a human-readable description of what went wrong and, where possible, how
  to resolve it. It is populated per instance when the exception is raised.
- **`detail`**: optional structured, machine-readable context about the error (for example
  the offending identifier), or `None` when there is no such context. It is also populated
  per instance.

## Why only `code` is shown in these pages

The reference pages below are generated directly from the exception classes. Because
`message` and `detail` are instance attributes that are only populated when an exception
is actually raised (inside each exception's `__init__`), they have no meaningful value at
the class level and would render as empty fields. To keep the documentation focused, the internal exception pages filter `message` and
`detail` out, so only the stable `code` is shown for each exception. The `code` is
therefore the canonical, documented identifier for every internal error; the accompanying
`message` and `detail` are constructed at raise time. Similarly, API exception subclass
pages show `status_code` and `code` (filtering out per-instance fields and inherited
base serialization helpers), and signal exception subclass pages omit repeated base
methods documented on `BaseSignalException`.

## How the families relate to each other

Within a family, every exception ultimately derives from that family's base error, so an
entire family can be caught through a single common type. The four bases are independent
roots; they are related by role rather than by inheritance:

- Services sit at the top of the call stack and may surface their own service exceptions
  or propagate framework and object exceptions raised beneath them.
- Database exceptions are translated by services. `UserAccountsService` translates
  `BaseDatabaseError` into `UserAccountsDatabaseError`; constraint violations during
  account creation or username updates can instead become
  `UserAccountUsernameAlreadyExistsError`. Database initialization errors derive from
  `DatabaseServiceError` (including `PersistentDatabaseUnavailableError` and
  `IncompatibleDatabaseSchemaError`, which always fails startup rather than falling back
  to an in-memory database).
- Config loading exceptions are handled at startup: the server prints the error message
  and returns, while the CLI translates `ServerConfigLoadError` into `CLIUsageError`.
  Both config and database exceptions inherit from `BaseInfrastructureError`.
- At the REST API boundary, framework, object, and service errors are wrapped by API
  exceptions. A matching wrapper copies the internal exception's `message`, `detail`,
  and `code`, and attaches an
  HTTP status code, so `code` is what links an internal error to the response a client
  ultimately sees.
- Account and authentication endpoints translate `UserAccountsDatabaseError` into a
  generic HTTP `500` response rather than exposing database error details.

For the individual errors in each group, see the Infrastructure Exceptions, Object
Exceptions, Service Exceptions, Framework Exceptions, Signal Exceptions, and API
Exceptions sections.
