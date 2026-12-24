import asyncio

import grpc

from consortium.server.grpc.generated import (
    generator_provider_pb2 as pb2,
    generator_provider_pb2_grpc as pb2_grpc,
)
from consortium.server.objects.remote_provider_objects import RemoteProviderSession
from consortium.server.services.remote_providers_service import RemoteProvidersService

_PROTOCOL_MAJOR_VERSION = "1"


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
        event = await self._read_event(context=context)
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
        self._remote_providers_service.add_remote_provider_session(session=session)
        try:
            await context.write(
                pb2.ServerCommand(
                    welcome=pb2.Welcome(
                        session_id=str(session.session_id),
                        heartbeat_timeout_seconds=self._heartbeat_timeout_seconds,
                    )
                )
            )
            while (event := await self._read_event(context=context)) is not (
                grpc.aio.EOF
            ):
                session.record_contact()
                match event.WhichOneof("payload"):
                    case "heartbeat":
                        pass
                    case "hello":
                        await context.abort(
                            grpc.StatusCode.FAILED_PRECONDITION,
                            "ProviderHello can only be sent once.",
                        )
                    # TODO: templates and builds.
                    case other:
                        await context.abort(
                            grpc.StatusCode.UNIMPLEMENTED,
                            f"The server does not support the event '{other}'.",
                        )
        finally:
            self._remote_providers_service.remove_remote_provider_session(
                session=session
            )

    async def _read_event(self, context: grpc.aio.ServicerContext):
        try:
            async with asyncio.timeout(self._heartbeat_timeout_seconds):
                return await context.read()
        except TimeoutError:
            await context.abort(
                grpc.StatusCode.DEADLINE_EXCEEDED,
                f"Nothing was received for {self._heartbeat_timeout_seconds:g} seconds.",
            )
