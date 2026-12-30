# Collect Files and Credentials

A common post-exploitation workflow runs a tool that an operator already uploaded as an
asset, saves the tool's raw output file as an artifact for later review, and parses any
credentials from that output into the server's credential store with provenance back to
the agent, task and artifact.

In this tutorial you build an agent capability that ties those three steps together.

**Services used:**

- [`agent_file_manager`](../../reference/services/agent-file-manager-service-reference.md)
  to read an uploaded asset and save an artifact attributed to the running agent
- [`credentials`](../../reference/services/credentials-service-reference.md) to ingest
  parsed credentials in a single deduplicated batch with full sighting provenance

This tutorial focuses on the services. For how capabilities fit into an agent handler and
how options work, see
[Agent Capabilities](../agents/building-an-agent-profile/agent-capabilities.md) and
[AgentHandler](../agents/building-an-agent-profile/agent-handler.md).

## Why `agent_file_manager` instead of `assets` and `artifacts`

Every extension receives `self.services.assets` and `self.services.artifacts`, which work
across the whole server. An agent capability also receives
`self.services.agent_file_manager`, which is bound to the agent the capability is running
for:

- Every artifact created through `agent_file_manager` is automatically attributed to
  `self.agent`, without passing `agent_id` by hand.
- `read_asset()` reads file bytes or text directly (either all at once or in chunks)
  without opening paths on disk yourself.

## Step 1: Declare options and read the asset in `on_launch()`

The capability takes the `asset_id` of the uploaded tool and an optional `origin` note
for credential sightings.

Validate and read the asset in `on_launch()`, *before* the task message is sent to the
agent. If the asset does not exist or is a directory, raise `AgentCapabilityLaunchError`
so the task ends cleanly as `ERRORED` without ever reaching the agent:

```python
class HarvestCredentialsCapability(BaseAgentCapability):
    name = "harvest_creds"
    description = (
        "Runs an uploaded tool on the agent, saves its raw output as an "
        "artifact, and stores the parsed credentials with their source."
    )
    authors = {"Your Name"}
    options = {
        SingleValueOption(
            name="asset_id",
            description="ID of the uploaded tool asset to run on the agent.",
            required=True,
            value_type=str,
        ),
        SingleValueOption(
            name="origin",
            description="Short label describing where the credentials came from.",
            required=False,
            default_value="cred-tool",
            value_type=str,
        ),
    }

    async def on_launch(
        self,
        task_launch_message: TaskLaunchMessageModel,
    ) -> TaskLaunchMessageModel:
        asset_id = task_launch_message.arguments["asset_id"]
        origin = task_launch_message.arguments["origin"]

        try:
            asset = self.services.agent_file_manager.get_asset(asset_id=asset_id)
            tool_bytes = self.services.agent_file_manager.read_asset(
                asset_id=asset_id,
                binary=True,
            )
        except (
            ResourceNotFoundError,
            IsADirectoryError,
            RepositoryFileDoesNotExistError,
        ) as exc:
            raise AgentCapabilityLaunchError(
                message=f"Cannot read tool asset '{asset_id}': {exc}",
            ) from exc

        self.environment.tool_name = asset.name
        self.environment.origin = origin

        # Strip server-only arguments and attach the tool binary as the payload.
        task_launch_message.arguments = {}
        task_launch_message.data["tool_name"] = asset.name
        task_launch_message.payload = Payload.from_bytes(
            tool_bytes,
            filename=asset.name,
        )
        return task_launch_message
```

Notice two patterns here:

- `self.environment` carries per-execution state (`tool_name` and `origin`) from
  `on_launch()` to `on_execute()`.
- Clearing `task_launch_message.arguments` keeps server-side IDs (`asset_id`) off the
  wire; the agent only receives `data["tool_name"]` and the binary `payload`.

## Step 2: Save the raw output as an artifact

When the agent finishes running the tool and replies with the output file attached to
`reply.payload`, store it with `create_artifact_file()` and log an artifact entry to the
task's event log:

```python
    async def on_execute(self) -> Success | Failure:
        reply = await self.recv_from_agent()
        if not reply.success:
            return Failure(task_output_message=reply)
        if reply.payload is None:
            return Failure(message="Agent returned no output file.")

        raw_output = await reply.payload.read()
        artifact = await self.services.agent_file_manager.create_artifact_file(
            content=raw_output,
            name=f"{self.environment.tool_name}.out",
            description=f"Raw output from {self.environment.tool_name}",
        )
        await self.event_logger.artifact(
            message=f"Saved output as '{artifact.name}' ({artifact.resource_id})",
        )
```

Saving the artifact *before* parsing gives you `artifact.resource_id` so every credential
extracted from the file can point back to the exact raw output it came from.

## Step 3: Batch-ingest credentials with provenance

Parse the tool's output (here, lines of `REALM\username:password` or `username:password`)
into `CredentialInput` objects and store them in one transaction with
`self.services.credentials.create_many()`:

```python
        items = self._parse_credentials(
            text=raw_output.decode("utf-8", errors="replace"),
            artifact_id=artifact.resource_id,
        )
        result = await self.services.credentials.create_many(items=items)
        return Success(
            message=(
                f"Saved artifact '{artifact.name}' and ingested "
                f"{result.created_count} new, {result.merged_count} merged "
                "credential(s)."
            ),
        )
```

Each `CredentialInput` records where the credential came from:

```python
            items.append(
                CredentialInput(
                    secret=secret,
                    secret_type=CredentialType.PASSWORD,
                    username=username,
                    realm=realm,
                    tags=("harvested",),
                    agent_id=self.agent.agent_id,
                    task_id=self.task.task_id,
                    artifact_id=artifact_id,
                    host=self.agent.hostname,
                    origin=self.environment.origin,
                )
            )
```

How `self.services.credentials` handles these records:

- **Automatic deduplication:** Credentials are identified by
  `(realm, username, secret_type, secret_hash)`. Duplicate entries within the same batch
  or across runs merge into a single `Credential` (`merged_count`) while recording each
  distinct source as a `CredentialSighting`.
- **Single transaction:** `create_many()` validates every item before writing, stores the
  batch atomically, and emits one `CREDENTIALS_BULK_INGESTED` summary event instead of
  flooding subscribers with per-credential events.
- **Secrets stay hidden by default:** `Credential` snapshots and events never carry the
  raw secret, and `CredentialInput`'s `repr` redacts it. To read a plaintext secret later,
  call `await self.services.credentials.get_secret(credential_id=...)` explicitly.
- **Safe provenance references:** `artifact_id` is recorded on the sighting for
  traceability, not as a foreign key, so deleting the artifact later never deletes the
  credential.

## Complete code

Add `HarvestCredentialsCapability` to your agent handler (and include it in
`AgentHandler.capabilities`):

```python
from consortium.api.models.enums import CredentialType
from consortium.framework.agents import (
    BaseAgentCapability,
    BaseAgentHandler,
    Failure,
    Payload,
    Success,
    TaskLaunchMessageModel,
)
from consortium.framework.object_exceptions import RepositoryFileDoesNotExistError
from consortium.framework.objects import CredentialInput
from consortium.framework.options import SingleValueOption
from consortium.framework.service_exceptions import ResourceNotFoundError
from consortium.framework.signal_exceptions import AgentCapabilityLaunchError


class HarvestCredentialsCapability(BaseAgentCapability):
    name = "harvest_creds"
    description = (
        "Runs an uploaded tool on the agent, saves its raw output as an "
        "artifact, and stores the parsed credentials with their source."
    )
    authors = {"Your Name"}
    options = {
        SingleValueOption(
            name="asset_id",
            description="ID of the uploaded tool asset to run on the agent.",
            required=True,
            value_type=str,
        ),
        SingleValueOption(
            name="origin",
            description="Short label describing where the credentials came from.",
            required=False,
            default_value="cred-tool",
            value_type=str,
        ),
    }

    async def on_launch(
        self,
        task_launch_message: TaskLaunchMessageModel,
    ) -> TaskLaunchMessageModel:
        asset_id = task_launch_message.arguments["asset_id"]
        origin = task_launch_message.arguments["origin"]

        try:
            asset = self.services.agent_file_manager.get_asset(asset_id=asset_id)
            tool_bytes = self.services.agent_file_manager.read_asset(
                asset_id=asset_id,
                binary=True,
            )
        except (
            ResourceNotFoundError,
            IsADirectoryError,
            RepositoryFileDoesNotExistError,
        ) as exc:
            raise AgentCapabilityLaunchError(
                message=f"Cannot read tool asset '{asset_id}': {exc}",
            ) from exc

        self.environment.tool_name = asset.name
        self.environment.origin = origin

        # Strip server-only arguments and attach the tool binary as the payload.
        task_launch_message.arguments = {}
        task_launch_message.data["tool_name"] = asset.name
        task_launch_message.payload = Payload.from_bytes(
            tool_bytes,
            filename=asset.name,
        )
        return task_launch_message

    async def on_execute(self) -> Success | Failure:
        reply = await self.recv_from_agent()
        if not reply.success:
            return Failure(task_output_message=reply)
        if reply.payload is None:
            return Failure(message="Agent returned no output file.")

        raw_output = await reply.payload.read()
        artifact = await self.services.agent_file_manager.create_artifact_file(
            content=raw_output,
            name=f"{self.environment.tool_name}.out",
            description=f"Raw output from {self.environment.tool_name}",
        )
        await self.event_logger.artifact(
            message=f"Saved output as '{artifact.name}' ({artifact.resource_id})",
        )

        items = self._parse_credentials(
            text=raw_output.decode("utf-8", errors="replace"),
            artifact_id=artifact.resource_id,
        )
        result = await self.services.credentials.create_many(items=items)
        return Success(
            message=(
                f"Saved artifact '{artifact.name}' and ingested "
                f"{result.created_count} new, {result.merged_count} merged "
                "credential(s)."
            ),
        )

    def _parse_credentials(
        self,
        text: str,
        artifact_id,
    ) -> list[CredentialInput]:
        items: list[CredentialInput] = []
        for raw_line in text.splitlines():
            line = raw_line.strip()
            if not line or ":" not in line:
                continue
            account, secret = line.split(":", 1)
            if not secret:
                continue
            if "\\" in account:
                realm, username = account.split("\\", 1)
            else:
                realm, username = None, account
            items.append(
                CredentialInput(
                    secret=secret,
                    secret_type=CredentialType.PASSWORD,
                    username=username,
                    realm=realm,
                    tags=("harvested",),
                    agent_id=self.agent.agent_id,
                    task_id=self.task.task_id,
                    artifact_id=artifact_id,
                    host=self.agent.hostname,
                    origin=self.environment.origin,
                )
            )
        return items


class AgentHandler(BaseAgentHandler):
    label = "acme.handlers.recon_agent"
    name = "Recon Agent Handler"
    description = "Runs recon capabilities including credential harvesting."
    version = "0.1.0"
    compatible_framework_version = ">=0.1.0a1"
    authors = {"Your Name"}

    agent_type = "recon_agent"
    capabilities = {HarvestCredentialsCapability}
```

## Try it out

1. Upload a tool file as an asset (see
   [Managing Assets](../../client-usage/resource-management/managing-assets.md)) and note
   its `resource_id`.
2. Implement the `harvest_creds` handler on your agent so it runs the binary attached to
   the launch message and returns its output file in the reply's binary payload.
3. Task the agent with `harvest_creds` and `asset_id=<id>`.
4. In the client, `artifact list` shows the saved `.out` file. `credential list` shows the
   credentials, and `credential sightings <credential_id>` shows the agent, task and artifact
   that each one came from.

## Next steps

- [Build a live status page](build-a-live-status-page.md) to expose operational state
  over HTTP with RBAC enforcement.
- [Working with Services](../working-with-services.md) for the full map of services
  available to extensions.
