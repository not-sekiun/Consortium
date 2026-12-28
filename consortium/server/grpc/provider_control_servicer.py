import asyncio
import contextlib
from collections.abc import Awaitable, Callable
from typing import Any

import grpc

from consortium.api.models.enums import EventLogEntryType, State
from consortium.framework.agents.base_agent_template import Options
from consortium.framework.framework_exceptions.base_framework_exception import (
    BaseFrameworkError,
)
from consortium.framework.service_exceptions.base_service_exception import (
    BaseServiceError,
)
from consortium.server.exceptions.service_exceptions.remote_providers_service_exceptions import (
    RemoteAgentTemplateNotFoundError,
)
from consortium.server.grpc.generated import (
    provider_pb2 as pb2,
    provider_pb2_grpc as pb2_grpc,
)
from consortium.server.grpc.option_conversion import (
    option_from_message,
    option_value_to_message,
)
from consortium.server.grpc.reading import read_message
from consortium.server.objects.remote_provider_objects import (
    RemoteProvider,
    RunCommand,
)
from consortium.server.remote.remote_agent_generator_run import RemoteAgentGeneratorRun
from consortium.server.remote.remote_agent_template import (
    RemoteAgentTemplateRegistration,
)
from consortium.server.remote.remote_listener_run import RemoteListenerRun
from consortium.server.remote.remote_listener_template import (
    RemoteListenerTemplateRegistration,
)
from consortium.server.services.remote_providers_service import RemoteProvidersService

_PROTOCOL_MAJOR_VERSION = "1"

_NO_REASON = "The remote provider gave no reason."

_STEP_STATES = {
    pb2.BUILD_STEP_STATE_RUNNING: State.RUNNING,
    pb2.BUILD_STEP_STATE_COMPLETED: State.COMPLETED,
    pb2.BUILD_STEP_STATE_ERRORED: State.ERRORED,
}

_LOG_ENTRY_TYPES = {
    pb2.LOG_ENTRY_TYPE_INFO: EventLogEntryType.INFO,
    pb2.LOG_ENTRY_TYPE_SUCCESS: EventLogEntryType.SUCCESS,
    pb2.LOG_ENTRY_TYPE_WARNING: EventLogEntryType.WARNING,
    pb2.LOG_ENTRY_TYPE_FAILURE: EventLogEntryType.FAILURE,
    pb2.LOG_ENTRY_TYPE_ERROR: EventLogEntryType.ERROR,
    pb2.LOG_ENTRY_TYPE_ARTIFACT: EventLogEntryType.ARTIFACT,
}


class ProviderControlServicer(pb2_grpc.ProviderControlServicer):
    def __init__(
        self,
        remote_providers_service: RemoteProvidersService,
        heartbeat_timeout_seconds: float,
    ):
        self._remote_providers_service = remote_providers_service
        self._heartbeat_timeout_seconds = heartbeat_timeout_seconds

    # `abort` raises, which ends the call.
    async def Connect(self, request_iterator, context: grpc.aio.ServicerContext):
        event = await read_message(
            context=context, timeout_seconds=self._heartbeat_timeout_seconds
        )
        if event is grpc.aio.EOF:
            return
        if event.WhichOneof("payload") != "hello":
            await context.abort(
                grpc.StatusCode.FAILED_PRECONDITION,
                "The first event has to be a ProviderHello.",
            )
        hello = event.hello
        if hello.protocol_version.split(".")[0] != _PROTOCOL_MAJOR_VERSION:
            await context.abort(
                grpc.StatusCode.FAILED_PRECONDITION,
                f"The server speaks version {_PROTOCOL_MAJOR_VERSION} of the protocol, "
                f"not '{hello.protocol_version}'.",
            )

        remote_provider = RemoteProvider(
            provider_name=hello.provider_name,
            protocol_version=hello.protocol_version,
            remote_address=context.peer(),
        )
        # gRPC allows one write at a time, and this task answers registrations while the
        # other one sends the commands of generators and listeners.
        write_lock = asyncio.Lock()

        async def write(command: pb2.ServerCommand) -> None:
            async with write_lock:
                await context.write(command)

        self._remote_providers_service.add(remote_provider=remote_provider)
        sender = None
        try:
            await write(
                pb2.ServerCommand(
                    welcome=pb2.Welcome(
                        heartbeat_timeout_seconds=self._heartbeat_timeout_seconds,
                    )
                )
            )
            sender = asyncio.create_task(
                self._send_commands(remote_provider=remote_provider, write=write)
            )
            while (
                event := await read_message(
                    context=context, timeout_seconds=self._heartbeat_timeout_seconds
                )
            ) is not grpc.aio.EOF:
                remote_provider.record_contact()
                match event.WhichOneof("payload"):
                    case "heartbeat":
                        pass
                    case "hello":
                        await context.abort(
                            grpc.StatusCode.FAILED_PRECONDITION,
                            "ProviderHello can only be sent once.",
                        )
                    case "register_agent_template":
                        await write(
                            pb2.ServerCommand(
                                register_agent_template_ack=self._register_agent_template(
                                    remote_provider=remote_provider,
                                    message=event.register_agent_template,
                                )
                            )
                        )
                    case "unregister_agent_template":
                        # One it does not have is gone, as it asked: its registration
                        # was refused, or it unregisters the template again.
                        with contextlib.suppress(RemoteAgentTemplateNotFoundError):
                            self._remote_providers_service.remove_remote_agent_template(
                                remote_provider=remote_provider,
                                label=event.unregister_agent_template.label,
                            )
                    case "register_listener_template":
                        await write(
                            pb2.ServerCommand(
                                register_listener_template_ack=self._register_listener_template(
                                    remote_provider=remote_provider,
                                    message=event.register_listener_template,
                                )
                            )
                        )
                    case "unregister_listener_template":
                        self._remote_providers_service.remove_remote_listener_template(
                            remote_provider=remote_provider,
                            label=event.unregister_listener_template.label,
                        )
                    # Empty, or from a newer minor version of the protocol.
                    case None:
                        await context.abort(
                            grpc.StatusCode.UNIMPLEMENTED,
                            "The server does not know this event.",
                        )
                    case (
                        "start_listener_ack"
                        | "stop_listener_ack"
                        | "listener_log_entry"
                        | "listener_finished"
                    ) as kind:
                        message = getattr(event, kind)
                        run = remote_provider.listener_runs.get(message.run_id)
                        # The provider may not know yet that a run is over.
                        if run is not None:
                            await self._apply_listener_event(
                                run=run, kind=kind, message=message
                            )
                    case kind:
                        message = getattr(event, kind)
                        run = remote_provider.agent_generator_runs.get(message.run_id)
                        # The provider may not know yet that a run is over.
                        if run is not None:
                            await self._apply_agent_generator_event(
                                run=run, kind=kind, message=message
                            )
        finally:
            self._remote_providers_service.remove(remote_provider=remote_provider)
            if sender is not None:
                sender.cancel()
                # Not awaited, which would raise its cancellation here.
                await asyncio.wait([sender])

    def _register_agent_template(
        self, remote_provider: RemoteProvider, message: pb2.RegisterAgentTemplate
    ) -> pb2.RegisterAgentTemplateAck:
        try:
            self._remote_providers_service.add_remote_agent_template(
                remote_provider=remote_provider,
                registration=RemoteAgentTemplateRegistration(
                    label=message.label,
                    name=message.name,
                    description=message.description,
                    version=message.version,
                    compatible_framework_version=message.compatible_framework_version,
                    authors=list(message.authors),
                    agent_type=message.agent_type,
                    compatible_listener_types=list(message.compatible_listener_types),
                    options=[
                        option_from_message(spec=spec) for spec in message.options
                    ],
                    build_steps=[
                        (build_step.name, build_step.description)
                        for build_step in message.build_steps
                    ],
                ),
            )
        # A ValueError is a message that is not a valid option.
        except (BaseServiceError, BaseFrameworkError, ValueError) as exc:
            return pb2.RegisterAgentTemplateAck(
                label=message.label, accepted=False, error_message=str(exc)
            )
        return pb2.RegisterAgentTemplateAck(label=message.label, accepted=True)

    def _register_listener_template(
        self, remote_provider: RemoteProvider, message: pb2.RegisterListenerTemplate
    ) -> pb2.RegisterListenerTemplateAck:
        try:
            self._remote_providers_service.add_remote_listener_template(
                remote_provider=remote_provider,
                registration=RemoteListenerTemplateRegistration(
                    label=message.label,
                    name=message.name,
                    description=message.description,
                    version=message.version,
                    compatible_framework_version=message.compatible_framework_version,
                    authors=list(message.authors),
                    listener_type=message.listener_type,
                    options=[
                        option_from_message(spec=spec) for spec in message.options
                    ],
                ),
            )
        # A ValueError is a message that is not a valid option.
        except (BaseServiceError, BaseFrameworkError, ValueError) as exc:
            return pb2.RegisterListenerTemplateAck(
                label=message.label, accepted=False, error_message=str(exc)
            )
        return pb2.RegisterListenerTemplateAck(label=message.label, accepted=True)

    async def _apply_agent_generator_event(
        self, run: RemoteAgentGeneratorRun, kind: str, message
    ) -> None:
        match kind:
            case "start_agent_generator_ack":
                run.answer_start(refusal=self._refusal(message=message))
            case "stop_agent_generator_ack":
                run.answer_stop(refusal=self._refusal(message=message))
            case "build_step_update":
                # A state from a newer minor version of the protocol is ignored.
                if message.state in _STEP_STATES:
                    await run.update_step(
                        step_name=message.step_name,
                        state=_STEP_STATES[message.state],
                        error_message=message.error_message,
                    )
            case "agent_generator_log_entry":
                await run.event_logger.log_event(
                    event_type=_LOG_ENTRY_TYPES.get(
                        message.type, EventLogEntryType.INFO
                    ),
                    message=message.message,
                )
            case "agent_generator_progress":
                await run.update_progress(
                    message=message.message, percent_complete=message.percent_complete
                )
            case "agent_generator_finished":
                if message.success:
                    run.finish(state=State.COMPLETED)
                else:
                    run.finish(
                        state=State.ERRORED,
                        error_message=message.error_message or _NO_REASON,
                    )

    async def _apply_listener_event(
        self, run: RemoteListenerRun, kind: str, message
    ) -> None:
        match kind:
            case "start_listener_ack":
                run.answer_start(
                    refusal=self._refusal(message=message), endpoint=message.endpoint
                )
            case "stop_listener_ack":
                run.answer_stop(refusal=self._refusal(message=message))
            case "listener_log_entry":
                await run.listener.event_logger.log_event(
                    event_type=_LOG_ENTRY_TYPES.get(
                        message.type, EventLogEntryType.INFO
                    ),
                    message=message.message,
                )
            case "listener_finished":
                if message.success:
                    run.finish(state=State.COMPLETED)
                else:
                    run.finish(
                        state=State.ERRORED,
                        error_message=message.error_message or _NO_REASON,
                    )

    @staticmethod
    def _refusal(
        message: (
            pb2.StartAgentGeneratorAck
            | pb2.StopAgentGeneratorAck
            | pb2.StartListenerAck
            | pb2.StopListenerAck
        ),
    ) -> str | None:
        return None if message.accepted else message.error_message or _NO_REASON

    async def _send_commands(
        self,
        remote_provider: RemoteProvider,
        write: Callable[[pb2.ServerCommand], Awaitable[None]],
    ) -> None:
        while True:
            command, run = await remote_provider.outgoing_commands.get()
            if command is RunCommand.START and run.finished.done():
                continue
            try:
                message = (
                    self._agent_generator_command_to_message(command=command, run=run)
                    if isinstance(run, RemoteAgentGeneratorRun)
                    else self._listener_command_to_message(command=command, run=run)
                )
            # Only a start has parameters. An OverflowError is an integer that is too
            # large for a float option.
            except (ValueError, OverflowError) as exc:
                run.finish(
                    state=State.ERRORED,
                    error_message=f"A parameter cannot be sent: {exc}.",
                )
                continue
            await write(message)

    def _agent_generator_command_to_message(
        self, command: RunCommand, run: RemoteAgentGeneratorRun
    ) -> pb2.ServerCommand:
        run_id = str(run.run_id)
        match command:
            case RunCommand.START:
                return pb2.ServerCommand(
                    start_agent_generator=pb2.StartAgentGenerator(
                        run_id=run_id,
                        template_label=run.agent_template.label,
                        payload_id=str(run.payload_id),
                        parameters=self._parameters_to_messages(
                            options=run.agent_template.options,
                            parameters=run.parameters,
                        ),
                    )
                )
            case RunCommand.STOP:
                return pb2.ServerCommand(
                    stop_agent_generator=pb2.StopAgentGenerator(run_id=run_id)
                )
            case RunCommand.CANCEL:
                return pb2.ServerCommand(
                    cancel_agent_generator=pb2.CancelAgentGenerator(run_id=run_id)
                )

    def _listener_command_to_message(
        self, command: RunCommand, run: RemoteListenerRun
    ) -> pb2.ServerCommand:
        run_id = str(run.run_id)
        match command:
            case RunCommand.START:
                return pb2.ServerCommand(
                    start_listener=pb2.StartListener(
                        run_id=run_id,
                        template_label=run.listener_template.label,
                        parameters=self._parameters_to_messages(
                            options=run.listener_template.options,
                            parameters=run.parameters,
                        ),
                    )
                )
            case RunCommand.STOP:
                return pb2.ServerCommand(stop_listener=pb2.StopListener(run_id=run_id))
            case RunCommand.CANCEL:
                return pb2.ServerCommand(
                    cancel_listener=pb2.CancelListener(run_id=run_id)
                )

    @staticmethod
    def _parameters_to_messages(
        options: dict[str, Options], parameters: dict[str, Any]
    ) -> dict[str, pb2.OptionValue]:
        return {
            name: option_value_to_message(option=options[name], value=value)
            for name, value in parameters.items()
            if value is not None
        }
