# Staging

Staging separates an initial program, the **stager**, from content it retrieves later.
In Consortium a **stage** is a server-managed delivery record backed by an existing
[payload](../../client-usage/resource-management/managing-payloads.md) or
[asset](../../client-usage/resource-management/managing-assets.md).

A stage is not an agent and never registers. The backing payload or asset owns the
files; the stage records the delivery rules (`enabled`, `allowed_listener_ids`,
`max_downloads`, optional `key`, and `stage_data`) and tracks how many times those bytes
have been acquired for delivery across the server.

Extensions access the shared
[staging service](../../reference/services/staging-service-reference.md) through
`self.services.staging`.

## Two staging models

Staging designs usually fall into two patterns depending on whether the stager registers
an agent session with the server. Both use the same stages in `self.services.staging`.

| | Transport-level ("dumb") | Session-level ("smart") |
|---|---|---|
| What does the server see? | A raw request at a listener, with no agent session for the stager. | The stager registers as an agent and gets its own session. |
| Which components implement it? | A `BaseListener` route (or a remote listener calling `ConsumeStage`). | A stager `BaseAgentHandler` with a delivery `BaseAgentCapability` and optional `BaseAgentHook`s. |
| What does registration mean? | There is no registration hook for the request. If the delivered stage later connects, that is a separate agent registration. | The handler's `ON_REGISTERED` hooks run for the stager itself, before any stage is served. A later full agent has its own separate session. |
| When to use it | Small, stateless stagers that fetch bytes from a URL or transport endpoint. | Stagers that report host details first, require server-side gating before consuming a stage, or need dynamic stage selection. |

[Agent hooks](building-an-agent-profile/agent-hooks.md) only observe agent lifecycle
transitions on their owning handler. To observe creation, updates, deletion, or delivery
of stages themselves, subscribe to [stage events](../event-hooks/event-types.md#stage-events)
(`STAGE_CREATED`, `STAGE_UPDATED`, `STAGE_DELETED`, `STAGE_SERVED`).

## Session-level staging with an agent handler

In session-level staging, the stager is a minimal agent with its own `agent_type` and
`BaseAgentHandler`. When the stager registers, an `ON_REGISTERED` hook decides whether to
accept the host and which stage to deliver, then queues a delivery capability on the
stager. Because `ON_REGISTERED` hooks run inline before registration completes, the
delivery task is already waiting when the stager polls for its first task.

```mermaid
sequenceDiagram
    participant S as Stager (Stage 0)
    participant L as Listener
    participant H as ON_REGISTERED Hook
    participant C as Stage Capability
    participant Stg as StagingService

    S->>L: register (payload_id or agent_type + host info)
    L->>H: ON_REGISTERED
    Note over H: Gate host or raise AgentRegistrationDeniedError
    H->>C: queue "stage" task with stage_id
    L-->>S: registration response (agent_id)
    S->>L: poll next task
    C->>Stg: consume(stage_id, listener_id)
    Stg-->>C: StageDelivery (download_count += 1, emits STAGE_SERVED)
    C-->>S: launch message with stage bytes
    S-->>C: handoff result
    C->>L: deregister stager (optional)
```

### 1. Define a delivery capability

A `BaseAgentCapability` consumes the stage from `self.services.staging` and delivers its
bytes to the stager. For single-message delivery, consume the stage in `on_launch()` and
attach it to `task_launch_message.payload` via `delivery.to_payload()`:

```python
from consortium.framework.agents import (
    AgentCapabilityLaunchError,
    BaseAgentCapability,
    Failure,
    Success,
    TaskLaunchMessageModel,
)
from consortium.framework.object_exceptions import RepositoryResourceFileSystemError
from consortium.framework.options import SingleValueOption
from consortium.framework.service_exceptions import StagingServiceError


class StageCapability(BaseAgentCapability):
    name = "stage"
    description = "Deliver a hosted stage to the stager agent."
    options = {
        SingleValueOption(
            name="stage_id",
            description="Stage ID or key to deliver.",
            value_type=str,
            required=True,
        ),
    }

    async def on_launch(
        self, task_launch_message: TaskLaunchMessageModel
    ) -> TaskLaunchMessageModel:
        # Remove stage_id before sending -- it is a server-side concern only.
        stage_identifier = task_launch_message.arguments.pop("stage_id")
        listener = self.agent.connected_listener
        listener_id = listener.listener_id if listener is not None else None

        try:
            async with await self.services.staging.consume(
                identifier=stage_identifier,
                listener_id=listener_id,
                metadata={"agent_id": str(self.agent.agent_id)},
            ) as delivery:
                task_launch_message.payload = await delivery.to_payload()
        except (StagingServiceError, RepositoryResourceFileSystemError) as exc:
            raise AgentCapabilityLaunchError(exc.message) from None

        return task_launch_message

    async def on_execute(self) -> Success | Failure | None:
        response = await self.recv_from_agent(timeout=60)
        if not response.success:
            return Failure(task_output_message=response)

        # Clean up the ephemeral stager session once handoff succeeds.
        await self.services.agents.deregister(agent_id=self.agent.agent_id)
        return response.to_outcome()
```

Passing `listener_id` ensures that a stage's `allowed_listener_ids` restriction is still
enforced when delivered through an agent session.

!!! tip "Streaming large stages"
    `delivery.to_payload()` loads the stage into a single message payload. For large
    stages that should be sent in chunks, consume the stage inside `on_execute()` and
    iterate over `delivery` with `async for chunk in delivery:`, forwarding each chunk
    with `await self.send_to_agent(data={"type": "chunk"}, payload=chunk)` (see
    [Pattern 3: Outgoing stream](common-agent-capability-patterns.md#pattern-3-outgoing-stream)).

### 2. Gate and queue delivery in an `ON_REGISTERED` hook

An `ON_REGISTERED` hook can inspect the stager's reported metadata before any stage is
consumed. Raising `AgentRegistrationDeniedError` rejects the stager and rolls back
registration without touching `download_count`.

There are two common ways for the hook to choose a stage:

- **Pre-bound stage**: the stager was built for a specific stage whose ID is recorded in
  the stager payload's `payload_data`.
- **Session-driven selection**: the hook picks a stage key dynamically from `self.agent`
  (for example, by `os` and `arch`).

```python
from consortium.framework.agents import (
    AgentLifecycleEvent,
    AgentRegistrationDeniedError,
    BaseAgentHook,
)
from consortium.framework.service_exceptions import ResourceNotFoundError


class AutoStageHook(BaseAgentHook):
    name = "auto_stage"
    description = "Validate the stager and queue stage delivery on registration."
    execution_triggers = {AgentLifecycleEvent.ON_REGISTERED}

    async def on_execute(self, event: AgentLifecycleEvent) -> None:
        # 1. Optional pre-stage gating before consuming any stage download.
        if self.agent.os != "linux":
            raise AgentRegistrationDeniedError(
                f"Unsupported OS for staging: {self.agent.os!r}"
            )

        # 2. Resolve the stage identifier.
        # Option A: pre-bound stage stored in payload_data when the stager was built.
        stage_identifier: str | None = None
        if self.agent.payload_id is not None:
            try:
                payload = self.services.payloads.get(resource_id=self.agent.payload_id)
            except ResourceNotFoundError:
                payload = None
            if payload is not None:
                payload_data = payload.data.get("payload_data") or {}
                if isinstance(payload_data, dict):
                    stage_identifier = payload_data.get("stage_id")

        # Option B: fall back to a stage key derived from the stager's environment.
        if stage_identifier is None:
            if not self.agent.arch:
                raise AgentRegistrationDeniedError(
                    "Stager did not report architecture."
                )
            stage_identifier = f"agent-{self.agent.os}-{self.agent.arch}"

        # 3. Queue the delivery capability before registration returns.
        await self.services.agents.task(
            agent_id=self.agent.agent_id,
            command="stage",
            arguments={"stage_id": stage_identifier},
        )
```

### 3. Wire the stager handler

Declare the handler with its own `agent_type`, the delivery capability, and the hook:

```python
from consortium.framework.agents import BaseAgentHandler


class AgentHandler(BaseAgentHandler):
    label = "example.handlers.stager"
    name = "Stager Handler"
    description = "Handler for session-level stagers."
    version = "0.1.0"
    compatible_framework_version = ">=0.1.0a1"
    authors = {"Your Name"}

    agent_type = "stager"
    capabilities = {StageCapability}
    hooks = [AutoStageHook]
```

### 4. Bind a stage at build time (optional)

For pre-bound stagers, a build step in the stager's `BaseAgentGenerator` can reserve a
payload ID, embed it in the stager source so the stager reports `payload_id` at
registration, and store the target `stage_id` in `payload_data`:

```python
from consortium.framework.agents import BaseAgentGeneratorBuildStep


class BuildStager(BaseAgentGeneratorBuildStep):
    name = "Build Stager"
    description = "Render the stager and bind it to a stage."

    async def build(self, parameters: dict) -> None:
        payload_id = self.services.agent_templates_payloads.reserve_id()
        source = (
            f"PAYLOAD_ID = {str(payload_id)!r}\n"
            f"SERVER = {parameters['remote_host']!r}\n"
        )
        await self.services.agent_templates_payloads.create_file(
            build_parameters=parameters,
            content=source,
            payload_id=payload_id,
            payload_data={"stage_id": parameters["stage_id"]},
            name="stager.py",
        )
```

A build step can also register a new stage programmatically instead of taking an existing
`stage_id`, by calling
`await self.services.staging.create(source_type=StageSourceType.PAYLOAD, resource_id=...)`
with `StageSourceType` from `consortium.api.models.enums`.

## Transport-level staging in a listener

When the stager does not register as an agent, a `BaseListener` consumes the stage
directly in its request handler and streams the bytes over its transport.

This is the pattern used by the bundled HTTP listener
(`consortium/extensions/listeners/consortium/http/listener.py`):

```python
from aiohttp import web

from consortium.framework.object_exceptions import RepositoryResourceFileSystemError
from consortium.framework.service_exceptions import StagingServiceError


async def handle_stage_request(self, request: web.Request) -> web.StreamResponse:
    stage_identifier = request.match_info["stage_identifier"]
    try:
        delivery = await self.services.staging.consume(
            identifier=stage_identifier,
            listener_id=self.listener_id,
            metadata={"remote_ip": request.remote},
        )
    except (StagingServiceError, RepositoryResourceFileSystemError) as exc:
        self.logger.warning(
            "Rejected stage request '{}' from {}: {}",
            stage_identifier,
            request.remote,
            exc.message,
        )
        # Return a uniform error status so probes cannot distinguish missing,
        # disabled, exhausted, or disallowed stages.
        return web.Response(status=401)

    async with delivery:
        response = web.StreamResponse(
            status=200,
            headers={
                "Content-Type": delivery.content_type,
                "Content-Length": str(delivery.size),
            },
        )
        await response.prepare(request)
        async for chunk in delivery:
            await response.write(chunk)
        await response.write_eof()
        return response
```

`delivery` handles both single-file and directory-backed payloads or assets: when the
backing resource is a directory, `StagingService.consume()` packs it as a zip archive
(`delivery.is_archive` is `True`, `delivery.filename` ends in `.zip`, and
`delivery.content_type` is `"application/zip"`).

Remote listeners built against the gRPC API use the
[`ConsumeStage`](../../server-api/remote-providers-api/running-listeners.md#consumestage)
RPC for the same transport-level flow.

## Delivery lifecycle and download accounting

All callers share the same stage state and accounting rules. Stages are stored in the
server's database and survive a restart. Every method that reads or changes a stage must
be awaited, and the `Stage` it returns is a snapshot: fetch the stage again to see later
changes.

- **Metadata reads are free**: `get()`, `get_by_key()`, and `get_all()` never modify
  `download_count`.
- **Stage status**: `stage.status` is `RESOURCE_MISSING` if the backing payload or asset
  was deleted or is missing on disk, otherwise `DISABLED`, `EXHAUSTED`, or `ACTIVE`. An
  `ACTIVE` stage can still reject a caller whose `listener_id` is not in
  `allowed_listener_ids`.
- **Atomic reservation**: `consume()` checks eligibility and reserves a download before
  preparing bytes. If two requests arrive with one download remaining, only one succeeds.
  If preparation fails or is cancelled before `consume()` returns, the server rolls back
  the count. If the server crashes in between, the download stays counted.
- **Counted on acquisition**: `STAGE_SERVED` is emitted when `consume()` hands a
  delivery to the caller, not when the remote recipient finishes reading every byte. If
  a network connection drops halfway through streaming, the download still counts and a
  single-use stage (`max_downloads=1`) becomes `EXHAUSTED`.
- **Close deliveries promptly**: Always wrap `delivery` in `async with delivery:` (or
  call `delivery.close()`) so open file handles and temporary archives are released
  immediately.

See [Managing Stages](../../client-usage/resource-management/managing-stages.md) for the
operator's workflow,
[Staging Service Reference](../../reference/services/staging-service-reference.md) for
the full service API, and
[Staging Service Errors](../../reference/services/service-exceptions/staging-service-errors.md)
for the exceptions extensions can handle.
