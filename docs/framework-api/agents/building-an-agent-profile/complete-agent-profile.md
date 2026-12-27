# Complete Agent Profile

Bringing all the files together for the Recon Agent. This is the full source for a
minimal but complete agent: the agent handler that runs its tasks, and the agent profile
that builds it. Each needs its own `manifest.json`, as shown in
[AgentHandler](agent-handler.md#setting-up-the-project-files) and
[Agents Overview](../agents-overview.md#project-structure).

## The agent handler

`consortium/extensions/handlers/recon_agent/agent_handler.py`:

```python
import pathlib

from consortium.framework.agents import (
    BaseAgentCapability,
    BaseAgentHandler,
    Failure,
    Success,
)
from consortium.framework.options import SingleValueOption


class InfoCapability(BaseAgentCapability):
    name = "info"
    description = "Return basic system information from the agent."
    authors = {"Your Name"}


class ShellCapability(BaseAgentCapability):
    name = "shell"
    description = "Execute a shell command on the agent."
    authors = {"Your Name"}
    options = {
        SingleValueOption(
            name="command",
            description="Shell command to execute.",
            required=True,
            value_type=str,
        ),
    }


class DownloadCapability(BaseAgentCapability):
    name = "download"
    description = "Download a file from the agent."
    authors = {"Your Name"}
    options = {
        SingleValueOption(
            name="source",
            description="Path on the agent to download.",
            required=True,
            value_type=str,
        ),
    }

    async def on_execute(self) -> Success | Failure | None:
        header = await self.recv_from_agent()
        if not header.success:
            return Failure(task_output_message=header)
        filename = pathlib.Path(header.data["path"]).name
        chunks = []
        while True:
            msg = await self.recv_from_agent()
            if not msg.success:
                return Failure(task_output_message=msg)
            if msg.data.get("type") == "chunk":
                if msg.payload is None:
                    return Failure(message="Chunk message has no payload.")
                chunks.append(await msg.payload.read())
            elif msg.data.get("type") == "end_of_transfer":
                break
        await self.services.agent_file_manager_service.create_artifact_file(
            content=b"".join(chunks),
            name=filename,
        )
        await self.event_logger.artifact(message=f"Downloaded '{filename}'")
        return Success(message="Download complete.")


class AgentHandler(BaseAgentHandler):
    label = "consortium.handlers.recon_agent"
    name = "Recon Agent Handler"
    description = "Runs the tasks of recon agents."
    version = "0.1.0"
    compatible_framework_version = ">=0.1.0a1"
    authors = {"Your Name"}

    agent_type = "recon_agent"
    capabilities = {
        InfoCapability,
        ShellCapability,
        DownloadCapability,
    }
```

## The agent profile

`consortium/extensions/agents/recon_agent/agent_generator.py`:

```python
from consortium.framework.agents import BaseAgentGenerator, BaseAgentGeneratorBuildStep
from consortium.framework.signal_exceptions import AgentGeneratorBuildStepRuntimeError


class BuildScript(BaseAgentGeneratorBuildStep):
    name = "Build Script"
    description = "Write the configured agent Python script."

    async def build(self, parameters: dict) -> None:
        template = (self.root_directory / "agent_source" / "agent.py").read_text()
        source = template.replace(
            'REMOTE_HOST = "127.0.0.1"',
            f"REMOTE_HOST = {repr(parameters['remote_host'])}",
        ).replace(
            "REMOTE_PORT = 4444",
            f"REMOTE_PORT = {repr(parameters['remote_port'])}",
        )
        await self.services.agent_templates_payloads_service.create_payload_file(
            build_parameters=parameters,
            content=source,
            name="agent.py",
        )


class AgentGenerator(BaseAgentGenerator):
    agent_generator_build_steps = [BuildScript]
```

`consortium/extensions/agents/recon_agent/agent_template.py`:

```python
from consortium.framework.agents import BaseAgentTemplate
from consortium.framework.options import ChoiceValueOption, SingleValueOption

from .agent_generator import AgentGenerator


class AgentTemplate(BaseAgentTemplate):
    label = "consortium.agents.recon_agent"
    name = "Recon Agent"
    description = (
        "A lightweight Python reconnaissance agent that supports shell execution "
        "and file download over a raw TCP JSON protocol."
    )
    version = "0.1.0"
    compatible_framework_version = ">=0.1.0a1"
    authors = {"Your Name"}

    agent_generator = AgentGenerator
    agent_type = "recon_agent"
    extension_dependencies = {"consortium.handlers.recon_agent"}
    compatible_listener_types = {"tcp_json"}

    options = {
        SingleValueOption(
            name="remote_host",
            description="Listener host address.",
            required=False,
            default_value="127.0.0.1",
            value_type=str,
        ),
        SingleValueOption(
            name="remote_port",
            description="Listener port.",
            required=False,
            default_value=4444,
            value_type=int,
            greater_than_or_equal_to=1,
            less_than_or_equal_to=65535,
        ),
    }
```

## Further examples

The bundled Eula agent profiles under `consortium/extensions/agents/consortium/eula/`
(`python/` and `golang/`) and their shared handler under
`consortium/extensions/handlers/consortium/eula/` (`agent_handler.py` and
`agent_capabilities/`) are the most complete reference implementations. Beyond the basic
pattern above, they demonstrate:

- A full suite of `BaseAgentCapability` subclasses in
  `handlers/consortium/eula/agent_capabilities/`, from
  simple request-response capabilities using the default `on_execute()` to capabilities
  with custom `on_launch()` and `on_execute()` hooks
- `DownloadCapability` and `UploadCapability` streaming compressed binary payloads and
  persisting downloaded files/directories through `self.services.agent_file_manager_service`
- Using `asyncio.create_subprocess_exec` inside a build step
  (`eula/python/agent_generator.py`) to invoke PyInstaller for compiling an executable,
  with proper error handling
- `on_started()` in the generator to check for required external tools before the
  pipeline begins
- `on_launch()` validating assets and stripping server-side arguments before they reach
  the agent (for example in `handlers/consortium/eula/agent_capabilities/upload.py`)
