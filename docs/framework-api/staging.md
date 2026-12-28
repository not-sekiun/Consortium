# Staging

Staging separates an initial program, the **stager**, from content it needs later.
In Consortium a **stage** is the server's record of how an existing
[payload](../client-usage/resource-management/managing-payloads.md) or
[asset](../client-usage/resource-management/managing-assets.md) can be served.
The stager can register as an agent. The stage itself never registers.

For example, suppose a stage refers to an asset containing a directory of files.
The asset owns the files. The stage records whether they are available and how many
times the server has made them available for delivery. An agent record, if there is
one, describes a separate session. Each has its own ID and lifetime.

## Does the stager register?

The terms "dumb" and "smart" describe how the stager interacts with the server.
They are informal names for two designs. Both use the same kind of stage.

| | Transport-level ("dumb") | Session-level ("smart") |
|---|---|---|
| What does the server see? | A request at a listener, with no agent session for the stager. | The stager registers as an agent and has its own session. |
| Which framework components are involved? | The listener handles the request as part of its protocol. | The stager has an agent handler, with capabilities and optional agent hooks. |
| What does registration mean here? | There is no registration hook for the request. A later agent registration is a separate event. | The handler's registration hooks apply to the stager itself. A later agent has its own lifecycle. |

A smart stager can have a stage associated with it in advance, or the association can
depend on the session. This distinction belongs to the extension. The framework has
no separate smart stage type.

[Agent hooks](agents/building-an-agent-profile/agent-hooks.md) respond to lifecycle
changes on agents owned by their handler. For example, a registration hook can record
that the stager has registered. That tells you nothing yet about whether the server
has served a stage. To observe changes to the stage itself, see
[stage events](event-hooks/event-types.md#stage-events).

## How the framework represents a stage

Extensions share one server-wide [staging service](../reference/services/staging-service-reference.md)
through §self.services.staging§. A stage belongs to this shared collection even when
only certain listeners may serve it.

- §stage_id§ identifies the stage. Its optional §key§ is another way to refer to it.
- §source_type§ and §resource_id§ identify the backing payload or asset.
- §enabled§, §allowed_listener_ids§ and §max_downloads§ describe the delivery rules.
  The download count belongs to the stage and is shared across listeners.

Reading a stage's metadata leaves its download count unchanged. Its §status§ tells
you whether the source is missing (§RESOURCE_MISSING§), the stage is disabled
(§DISABLED§), the download limit has been reached (§EXHAUSTED§), or the stage is
available (§ACTIVE§). An active stage can still restrict which listeners may serve it.

## What counts as a download?

The service reserves a download before it prepares the content. If two requests
arrive with one download left, only one can claim it. If preparation fails before
the service returns a delivery, it restores the count.

§STAGE_SERVED§ means the server made a delivery available to the caller. It does
not confirm that the recipient received every byte. For example, if the connection
drops halfway through the transfer, the stage can still show §EXHAUSTED§.

See [Managing Stages](../client-usage/resource-management/managing-stages.md) for
the operator's view and [Staging Service Errors](../reference/services/service-exceptions/staging-service-errors.md)
for the errors extensions can encounter.
