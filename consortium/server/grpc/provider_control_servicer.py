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
from consortium.server.exceptions.service_exceptions.base_service_exception import (
    BaseServiceError,
)
from consortium.server.exceptions.service_exceptions.remote_providers_service_exceptions import (
    RemoteAgentTemplateNotFoundError,
)
from consortium.server.grpc.generated import (
    generator_provider_pb2 as pb2,
    generator_provider_pb2_grpc as pb2_grpc,
)
from consortium.server.grpc.option_conversion import (
    option_from_message,
    option_value_to_message,
)
from consortium.server.grpc.reading import read_message
from consortium.server.objects.remote_provider_objects import (
    RemoteProviderSession,
    RunCommand,
)
from consortium.server.remote.remote_agent_template import (
    RemoteAgentTemplateRegistration,
)
from consortium.server.remote.remote_build import RemoteBuild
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

        session = RemoteProviderSession(
            provider_name=hello.provider_name,
            protocol_version=hello.protocol_version,
            remote_address=context.peer(),
        )
        # gRPC allows one write at a time, and this task answers registrations while the
        # other one sends the commands of builds and listeners.
        write_lock = asyncio.Lock()

        async def write(command: pb2.ServerCommand) -> None:
            async with write_lock:
                await context.write(command)

        self._remote_providers_service.add_remote_provider_session(session=session)
        sender = None
        try:
            await write(
                pb2.ServerCommand(
                    welcome=pb2.Welcome(
                        session_id=str(session.session_id),
                        heartbeat_timeout_seconds=self._heartbeat_timeout_seconds,
                    )
                )
            )
            sender = asyncio.create_task(
                self._send_commands(session=session, write=write)
            )
            while (
                event := await read_message(
                    context=context, timeout_seconds=self._heartbeat_timeout_seconds
                )
            ) is not grpc.aio.EOF:
                session.record_contact()
                match event.WhichOneof("payload"):
                    case "heartbeat":
                        pass
                    case "hello":
                        await context.abort(
                            grpc.StatusCode.FAILED_PRECONDITION,
                            "ProviderHello can only be sent once.",
                        )
                    case "register_template":
                        await write(
                            pb2.ServerCommand(
                                registration_result=self._register_template(
                                    session=session, message=event.register_template
                                )
                            )
                        )
                    case "unregister_template":
                        # One it does not have is gone, as it asked: its registration
                        # was refused, or it unregisters the template again.
                        with contextlib.suppress(RemoteAgentTemplateNotFoundError):
                            self._remote_providers_service.remove_remote_agent_template(
                                session=session, label=event.unregister_template.label
                            )
                    case "register_listener_template":
                        await write(
                            pb2.ServerCommand(
                                registration_result=self._register_listener_template(
                                    session=session,
                                    message=event.register_listener_template,
                                )
                            )
                        )
                    case "unregister_listener_template":
                        self._remote_providers_service.remove_remote_listener_template(
                            session=session,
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
                        run = session.listener_runs.get(message.run_id)
                        # The provider may not know yet that a run is over.
                        if run is not None:
                            self._apply_listener_event(
                                run=run, kind=kind, message=message
                            )
                    case kind:
                        message = getattr(event, kind)
                        build = session.builds.get(message.build_id)
                        # The provider may not know yet that a build is over.
                        if build is not None:
                            self._apply_build_event(
                                build=build, kind=kind, message=message
                            )
        finally:
            self._remote_providers_service.remove_remote_provider_session(
                session=session
            )
            if sender is not None:
                sender.cancel()
                # Not awaited, which would raise its cancellation here.
                await asyncio.wait([sender])

    def _register_template(
        self, session: RemoteProviderSession, message: pb2.RegisterTemplate
    ) -> pb2.RegistrationResult:
        try:
            self._remote_providers_service.add_remote_agent_template(
                session=session,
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
            return pb2.RegistrationResult(
                request_id=message.request_id, accepted=False, error_message=str(exc)
            )
        return pb2.RegistrationResult(request_id=message.request_id, accepted=True)

    def _register_listener_template(
        self, session: RemoteProviderSession, message: pb2.RegisterListenerTemplate
    ) -> pb2.RegistrationResult:
        try:
            self._remote_providers_service.add_remote_listener_template(
                session=session,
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
            return pb2.RegistrationResult(
                request_id=message.request_id, accepted=False, error_message=str(exc)
            )
        return pb2.RegistrationResult(request_id=message.request_id, accepted=True)

    def _apply_build_event(self, build: RemoteBuild, kind: str, message) -> None:
        match kind:
            case "start_build_ack":
                build.answer_start(refusal=self._refusal(message=message))
            case "stop_build_ack":
                build.answer_stop(refusal=self._refusal(message=message))
            case "build_step_update":
                # A state from a newer minor version of the protocol is ignored.
                if message.state in _STEP_STATES:
                    build.update_step(
                        step_name=message.step_name,
                        state=_STEP_STATES[message.state],
                        error_message=message.error_message,
                    )
            case "build_log_entry":
                build.event_logger.log_event(
                    event_type=_LOG_ENTRY_TYPES.get(
                        message.type, EventLogEntryType.INFO
                    ),
                    message=message.message,
                )
            case "build_progress":
                build.update_progress(
                    percent_complete=message.percent_complete, message=message.message
                )
            case "build_finished":
                if message.success:
                    build.finish(state=State.COMPLETED)
                else:
                    build.finish(
                        state=State.ERRORED,
                        error_message=message.error_message or _NO_REASON,
                    )

    def _apply_listener_event(self, run: RemoteListenerRun, kind: str, message) -> None:
        match kind:
            case "start_listener_ack":
                run.answer_start(
                    refusal=self._refusal(message=message), endpoint=message.endpoint
                )
            case "stop_listener_ack":
                run.answer_stop(refusal=self._refusal(message=message))
            case "listener_log_entry":
                run.listener.event_logger.log_event(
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
            pb2.StartBuildAck
            | pb2.StopBuildAck
            | pb2.StartListenerAck
            | pb2.StopListenerAck
        ),
    ) -> str | None:
        return None if message.accepted else message.error_message or _NO_REASON

    async def _send_commands(
        self,
        session: RemoteProviderSession,
        write: Callable[[pb2.ServerCommand], Awaitable[None]],
    ) -> None:
        while True:
            command, run = await session.outgoing_commands.get()
            if command is RunCommand.START and run.finished.done():
                continue
            try:
                message = (
                    self._build_command_to_message(command=command, build=run)
                    if isinstance(run, RemoteBuild)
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

    def _build_command_to_message(
        self, command: RunCommand, build: RemoteBuild
    ) -> pb2.ServerCommand:
        build_id = str(build.build_id)
        match command:
            case RunCommand.START:
                return pb2.ServerCommand(
                    start_build=pb2.StartBuild(
                        build_id=build_id,
                        template_label=build.agent_template.label,
                        payload_id=str(build.payload_id),
                        parameters=self._parameters_to_messages(
                            options=build.agent_template.options,
                            parameters=build.parameters,
                        ),
                    )
                )
            case RunCommand.STOP:
                return pb2.ServerCommand(stop_build=pb2.StopBuild(build_id=build_id))
            case RunCommand.CANCEL:
                return pb2.ServerCommand(
                    cancel_build=pb2.CancelBuild(build_id=build_id)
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
