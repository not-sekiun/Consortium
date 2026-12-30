# Give Every Agent Its Own Key

When every agent shares one key, capturing a single agent exposes all of them: the key
pulled from one implant decrypts the traffic of the whole fleet. Giving each agent its
own key contains that blast radius. One captured agent reveals only its own traffic, and
revoking it leaves the rest untouched.

In this tutorial you build an agent generator that mints a fresh key for every payload it
builds and embeds it in that payload, and a listener that looks each agent's key up again
to protect its traffic. The keys live in the server's shared encryption pool, so the
listener never has to be told them out of band.

**Services used:**

- [`encryption`](../../reference/services/encryption-service-reference.md) to create a
  per-agent key, wrap it in a named profile and pack or unpack traffic with it
- [`agent_templates_payloads`](../../reference/services/agent-templates-payloads-service-reference.md)
  to store the built payload and tag it with its key and profile
- [`payloads`](../../reference/services/payloads-service-reference.md) and
  [`connected_agents`](../../reference/services/connected-agents-service-reference.md) so
  the listener can find a registered agent's profile and move its messages

This tutorial focuses on the services. For the full lifecycle of each extension, see
[Building an Agent Profile](../agents/building-an-agent-profile/agent-generator.md) and
[Building a Listener Profile](../listeners/building-a-listener-profile/project-setup.md).

## How the key reaches both sides

An agent and the server must hold the same key without an operator copying it anywhere:

1. The generator reserves the payload's ID, creates a symmetric key named after it, and
   wraps that key in a **profile**: a named recipe for a transform pipeline. A profile
   stores its key by canonical ID, so renaming or listing keys later never breaks it.
2. The generator writes the key into the agent source and records the profile's ID in the
   payload's metadata, then stores the payload under the reserved ID.
3. The agent registers with its `payload_id`. The listener reads that payload's metadata,
   finds the profile, and resolves it to a runnable pipeline once per agent.
4. From then on the listener packs every downlink and unpacks every uplink with that
   agent's pipeline. A different agent's key cannot read or forge the traffic.

## Project layout

The generator and the listener are two extensions. Create them side by side:

```
consortium/extensions/agents/keyed_agent/
├── manifest.json
├── agent_template.py
├── agent_generator.py
└── agent_source/
    └── agent.py
consortium/extensions/listeners/keyed_listener/
├── manifest.json
├── listener_template.py
└── listener.py
```

This tutorial covers `agent_generator.py` and the parts of `listener.py` that use the
key. The templates, the agent source and the listener's wire handling follow the two
building guides linked above.

## Step 1: Mint a key for each payload

The build step runs once per payload. Reserve the payload ID first, so the key can be
named after the payload it belongs to and the agent can be built around a known ID.
`encryption.create_symmetric_key` generates and stores the key; `get_key_secret` returns
its raw bytes, the only point where the secret leaves the pool.

```python
import base64

from consortium.api.models.enums import EncryptionKeyAlgorithm
from consortium.framework.agents import BaseAgentGeneratorBuildStep


class BuildKeyedAgent(BaseAgentGeneratorBuildStep):
    name = "Build Keyed Agent"
    description = "Mint a per-agent key and build it into the payload."

    async def build(self, parameters: dict) -> None:
        payload_id = self.services.agent_templates_payloads.reserve_id()

        key = await self.services.encryption.create_symmetric_key(
            name=f"keyed-agent-{payload_id}",
            algorithm=EncryptionKeyAlgorithm.AES_256_GCM,
            description="Traffic key for one keyed agent.",
        )
        secret = await self.services.encryption.get_key_secret(key_id=key.key_id)
```

`reserve_id()` is synchronous; the encryption calls are coroutines, like every call that
touches the database. The key name must be unique and must not itself look like a UUID, so
`keyed-agent-<payload_id>` is safe: it is prefixed, not a bare ID.

## Step 2: Wrap the key in a profile

A profile turns one or more keys into a named pipeline the listener can resolve without
knowing how it was built. Here the pipeline is a single AES-256-GCM step keyed by the key
you just made. `create_profile` rewrites the `key_ref` to the key's canonical ID.

```python
        from consortium.framework.crypto import PipelineSpecModel

        profile = await self.services.encryption.create_profile(
            name=f"keyed-agent-{payload_id}",
            spec=PipelineSpecModel.model_validate(
                {"steps": [{"type": "aes_gcm", "key_ref": str(key.key_id)}]}
            ),
            description="Traffic profile for one keyed agent.",
        )
```

AES-GCM authenticates as well as encrypts, so a tampered or truncated packet fails to
unpack rather than decrypting to garbage. For a byte-stream transport rather than
datagrams, add a `{"type": "length_prefix"}` step so the receiver knows where each packet
ends; see the [crypto reference](../../reference/framework/crypto-reference.md) for the
full set of steps.

## Step 3: Build the key into the payload and store it

Write the key into the agent source so the agent can pack its own traffic, and record the
profile's ID in the payload's metadata so the listener can find it later. Store the
payload under the ID you reserved in Step 1.

```python
        template_path = self.root_directory / "agent_source" / "agent.py"
        source = template_path.read_text(encoding="utf-8").replace(
            'AGENT_KEY_B64 = ""',
            f"AGENT_KEY_B64 = {base64.b64encode(secret.secret_bytes).decode()!r}",
        )

        await self.services.agent_templates_payloads.create_file(
            build_parameters=parameters,
            content=source,
            payload_id=payload_id,
            name="agent.py",
            payload_data={
                "encryption_key_id": str(key.key_id),
                "encryption_profile_id": str(profile.profile_id),
            },
        )
```

`payload_data` is free-form metadata the core never interprets. Recording the profile ID
there is what lets the listener rediscover the key from nothing but the agent's
`payload_id`. The payload's bytes carry the key; its metadata carries the pointer.

## Step 4: Protect each agent's traffic in the listener

The listener needs no new wire messages. When an agent registers, it already sends its
`payload_id` (see [The Agent Protocol](../agents/agent-protocol.md)). Read that payload's
metadata, resolve its profile once, and keep the pipeline for the life of the session:

```python
    async def _pipeline_for(self, payload_id):
        payload = self.services.payloads.get(resource_id=payload_id)
        profile_id = payload.data["encryption_profile_id"]
        return await self.services.encryption.resolve_pipeline(profile_id=profile_id)
```

`resolve_pipeline` loads the profile and its key in one step and returns a
`TransformPipeline`. The pipeline is synchronous, so once you hold it you pack and unpack
each packet with no further database access, which matters on a hot receive loop:

```python
        pipeline = await self._pipeline_for(payload_id)

        # An uplink frame from the agent, decrypted for the framework.
        plaintext = pipeline.unpack(ciphertext)

        # A downlink frame for the agent, encrypted on the way out.
        ciphertext = pipeline.pack(plaintext)
```

Everything else is the ordinary listener loop from
[The Agent-Listener Protocol](../listeners/building-a-listener-profile/listener-protocol.md):
`self.services.connected_agents.register(...)` on the first message, then
`get_next_task_message_sequential(...)` for downlink and `submit_task_message(...)` for
uplink. Only the bytes on the wire change: unpack what comes in before handing it to
`connected_agents`, and pack what goes out after. Because each agent resolves a different
profile, a key lifted from one agent unpacks only that agent's traffic.

## Complete build step

`consortium/extensions/agents/keyed_agent/agent_generator.py`:

```python
import base64

from consortium.api.models.enums import EncryptionKeyAlgorithm
from consortium.framework.agents import BaseAgentGenerator, BaseAgentGeneratorBuildStep
from consortium.framework.crypto import PipelineSpecModel


class BuildKeyedAgent(BaseAgentGeneratorBuildStep):
    name = "Build Keyed Agent"
    description = "Mint a per-agent key and build it into the payload."

    async def build(self, parameters: dict) -> None:
        payload_id = self.services.agent_templates_payloads.reserve_id()

        key = await self.services.encryption.create_symmetric_key(
            name=f"keyed-agent-{payload_id}",
            algorithm=EncryptionKeyAlgorithm.AES_256_GCM,
            description="Traffic key for one keyed agent.",
        )
        secret = await self.services.encryption.get_key_secret(key_id=key.key_id)

        profile = await self.services.encryption.create_profile(
            name=f"keyed-agent-{payload_id}",
            spec=PipelineSpecModel.model_validate(
                {"steps": [{"type": "aes_gcm", "key_ref": str(key.key_id)}]}
            ),
            description="Traffic profile for one keyed agent.",
        )

        template_path = self.root_directory / "agent_source" / "agent.py"
        source = template_path.read_text(encoding="utf-8").replace(
            'AGENT_KEY_B64 = ""',
            f"AGENT_KEY_B64 = {base64.b64encode(secret.secret_bytes).decode()!r}",
        )

        await self.services.agent_templates_payloads.create_file(
            build_parameters=parameters,
            content=source,
            payload_id=payload_id,
            name="agent.py",
            payload_data={
                "encryption_key_id": str(key.key_id),
                "encryption_profile_id": str(profile.profile_id),
            },
        )
        self.logger.success(
            "Built a keyed agent with its own profile '{}'.", profile.name
        )


class AgentGenerator(BaseAgentGenerator):
    agent_generator_build_steps = [BuildKeyedAgent]
```

## Try it out

1. Install the agent and listener extensions and restart the server.
2. Build two payloads from the keyed agent template, either from the client with
   `generator create` and `generator start`, or from the
   [Set up an operation in one step](set-up-an-operation-in-one-step.md) plugin.
3. List the keys and profiles the builds created, with the client's `encryption` commands
   or the REST API. Each payload has its own `keyed-agent-<payload_id>` key and profile.
4. Point an agent at the listener. Its traffic is now packed with its own key. Delete that
   agent's key and the rest of the fleet keeps running, because no other agent shares it.

## Next steps

- [Set up an operation in one step](set-up-an-operation-in-one-step.md) to start the
  listener and build a payload from one plugin.
- The [encryption service reference](../../reference/services/encryption-service-reference.md)
  for keypairs, TLS certificates, signing and key exchange beyond symmetric traffic keys.
