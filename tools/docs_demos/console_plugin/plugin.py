import asyncio

from consortium.framework.channels import ChannelDirection, ChannelSpec
from consortium.framework.plugins import BasePlugin


class Plugin(BasePlugin):
    label = "docs_demos.plugins.console"
    name = "Docs Demo Console"
    description = "Opens a channel that runs each line in the lab container's shell."
    version = "0.1.0"
    compatible_framework_version = ">=0.1.0a1"
    authors = {"not-sekiun"}

    async def on_running(self) -> None:
        channel = self.services.channels.open(
            spec=ChannelSpec(name="console", direction=ChannelDirection.BIDIRECTIONAL),
            data={},
        )
        await channel.put(b"Connected to the console of c2.\n")
        async for line in channel:
            process = await asyncio.create_subprocess_shell(
                line.decode(),
                cwd="/consortium",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
            )
            output, _ = await process.communicate()
            if output:
                await channel.put(output)
        await self.stop_event.wait()
