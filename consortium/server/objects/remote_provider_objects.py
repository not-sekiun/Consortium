import asyncio
import uuid
from enum import Enum, auto
from typing import TYPE_CHECKING

from consortium.framework._core.utils import utc_now

if TYPE_CHECKING:
    from consortium.server.remote.remote_agent_template import RemoteAgentTemplate
    from consortium.server.remote.remote_build import RemoteBuild


class BuildCommand(Enum):
    START = auto()
    STOP = auto()
    CANCEL = auto()


# The connection of a remote provider, from its hello until it disconnects.
class RemoteProviderSession:
    def __init__(self, provider_name: str, protocol_version: str, remote_address: str):
        self.session_id = uuid.uuid4()
        self.provider_name = provider_name
        self.protocol_version = protocol_version
        self.remote_address = remote_address
        self.datetime_connected = utc_now()
        self.datetime_last_seen = self.datetime_connected
        # By label.
        self.agent_templates: dict[str, RemoteAgentTemplate] = {}
        # The builds that are not over, by ID.
        self.builds: dict[str, RemoteBuild] = {}
        # Sent by the task that owns the connection.
        self.outgoing_commands: asyncio.Queue[tuple[BuildCommand, RemoteBuild]] = (
            asyncio.Queue()
        )

    def __str__(self) -> str:
        return f"'{self.provider_name}' ({self.session_id})"

    def __repr__(self) -> str:
        return (
            f"RemoteProviderSession("
            f"session_id={self.session_id!r}, "
            f"provider_name={self.provider_name!r}, "
            f"protocol_version={self.protocol_version!r}, "
            f"remote_address={self.remote_address!r}, "
            f"datetime_connected={self.datetime_connected!r}, "
            f"datetime_last_seen={self.datetime_last_seen!r}"
            f")"
        )

    def record_contact(self) -> None:
        self.datetime_last_seen = utc_now()

    def start_build(self, build: RemoteBuild) -> None:
        self.builds[str(build.build_id)] = build
        self.outgoing_commands.put_nowait((BuildCommand.START, build))

    # Returns why the provider refused, or None if the build has ended.
    async def stop_build(self, build: RemoteBuild) -> str | None:
        if build.finished.done():
            return None
        build.stop_answer = asyncio.get_running_loop().create_future()
        self.outgoing_commands.put_nowait((BuildCommand.STOP, build))
        return await build.stop_answer

    # Does not wait, so a cancellation cannot interrupt it.
    def close_build(self, build: RemoteBuild) -> None:
        del self.builds[str(build.build_id)]
        if not build.finished.done():
            self.outgoing_commands.put_nowait((BuildCommand.CANCEL, build))
