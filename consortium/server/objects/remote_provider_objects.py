import asyncio
import uuid
from enum import Enum, auto
from typing import TYPE_CHECKING

from consortium.api.models.enums import State
from consortium.framework._core.utils import utc_now

if TYPE_CHECKING:
    from consortium.server.remote.remote_agent_generator_run import (
        RemoteAgentGeneratorRun,
    )
    from consortium.server.remote.remote_agent_template import RemoteAgentTemplate
    from consortium.server.remote.remote_listener_run import RemoteListenerRun
    from consortium.server.remote.remote_listener_template import (
        RemoteListenerTemplate,
    )


# What a provider is told to do with a run of a generator or listener.
class RunCommand(Enum):
    START = auto()
    STOP = auto()
    CANCEL = auto()


# The connection of a remote provider, from its hello until it disconnects.
class RemoteProvider:
    def __init__(self, provider_name: str, protocol_version: str, remote_address: str):
        self.provider_id = uuid.uuid4()
        self.provider_name = provider_name
        self.protocol_version = protocol_version
        self.remote_address = remote_address
        self.datetime_connected = utc_now()
        self.datetime_last_seen = self.datetime_connected
        # By label.
        self.agent_templates: dict[str, RemoteAgentTemplate] = {}
        # The runs of generators that are not over, by ID.
        self.agent_generator_runs: dict[str, RemoteAgentGeneratorRun] = {}
        # By label.
        self.listener_templates: dict[str, RemoteListenerTemplate] = {}
        # The runs of listeners that are not over, by ID.
        self.listener_runs: dict[str, RemoteListenerRun] = {}
        # Sent by the task that owns the connection.
        self.outgoing_commands: asyncio.Queue[
            tuple[RunCommand, RemoteAgentGeneratorRun | RemoteListenerRun]
        ] = asyncio.Queue()

    def __str__(self) -> str:
        return f"'{self.provider_name}' ({self.provider_id})"

    def __repr__(self) -> str:
        return (
            f"RemoteProvider("
            f"provider_id={self.provider_id!r}, "
            f"provider_name={self.provider_name!r}, "
            f"protocol_version={self.protocol_version!r}, "
            f"remote_address={self.remote_address!r}, "
            f"datetime_connected={self.datetime_connected!r}, "
            f"datetime_last_seen={self.datetime_last_seen!r}"
            f")"
        )

    def record_contact(self) -> None:
        self.datetime_last_seen = utc_now()

    def start_agent_generator_run(self, run: RemoteAgentGeneratorRun) -> None:
        self.agent_generator_runs[str(run.run_id)] = run
        self.outgoing_commands.put_nowait((RunCommand.START, run))

    # Returns why the provider refused, or None if the run has ended.
    async def stop_agent_generator_run(
        self, run: RemoteAgentGeneratorRun
    ) -> str | None:
        if run.finished.done():
            return None
        run.stop_answer = asyncio.get_running_loop().create_future()
        self.outgoing_commands.put_nowait((RunCommand.STOP, run))
        return await run.stop_answer

    # Does not wait, so a cancellation cannot interrupt it.
    def close_agent_generator_run(self, run: RemoteAgentGeneratorRun) -> None:
        del self.agent_generator_runs[str(run.run_id)]
        if not run.finished.done():
            self.outgoing_commands.put_nowait((RunCommand.CANCEL, run))

    def start_listener_run(self, run: RemoteListenerRun) -> None:
        self.listener_runs[str(run.run_id)] = run
        self.outgoing_commands.put_nowait((RunCommand.START, run))

    # Returns why the provider refused, or None if the run has ended.
    async def stop_listener_run(self, run: RemoteListenerRun) -> str | None:
        if run.finished.done():
            return None
        run.stop_answer = asyncio.get_running_loop().create_future()
        self.outgoing_commands.put_nowait((RunCommand.STOP, run))
        return await run.stop_answer

    # Does not wait, so a cancellation cannot interrupt it.
    def close_listener_run(self, run: RemoteListenerRun) -> None:
        del self.listener_runs[str(run.run_id)]
        if not run.finished.done():
            self.outgoing_commands.put_nowait((RunCommand.CANCEL, run))
            # Ends the calls of the provider that wait for a task message.
            run.finish(state=State.CANCELLED)
