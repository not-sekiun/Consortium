import asyncio
import json
import math
from typing import NoReturn

import grpc
from loguru import logger

from consortium.framework.agents.agent_message_models import (
    Payload,
    RegistrationMessageModel,
    TaskOutputMessageModel,
)
from consortium.framework.framework_exceptions.agent_capabilities_framework_exceptions import (
    PayloadTooLargeError,
)
from consortium.framework.object_exceptions.agent_object_exceptions import (
    AgentCreationError,
    AgentRegistrationDeniedError,
)
from consortium.framework.object_exceptions.repository_object_exceptions import (
    RepositoryResourceFileSystemError,
)
from consortium.framework.service_exceptions.agents_service_exceptions import (
    AgentNotFoundError,
)
from consortium.framework.service_exceptions.staging_service_exceptions import (
    InvalidStageDataError,
    StageDisabledError,
    StageExhaustedError,
    StageListenerNotAllowedError,
    StageNotFoundError,
    StageResourceMissingError,
    StagingDatabaseError,
)
from consortium.server.exceptions.service_exceptions.remote_providers_service_exceptions import (
    RemoteListenerRunNotFoundError,
)
from consortium.server.grpc.generated import (
    provider_pb2 as pb2,
    provider_pb2_grpc as pb2_grpc,
)
from consortium.server.grpc.reading import read_message
from consortium.server.remote.remote_listener_run import RemoteListenerRun
from consortium.server.services.remote_providers_service import RemoteProvidersService

_CHUNK_SIZE = 64 * 1024
_MAX_STAGE_METADATA_BYTES = 64 * 1024


def _reject_json_constant(token: str) -> NoReturn:
    raise ValueError(f"Unsupported JSON constant: {token}")


def _parse_finite_float(token: str) -> float:
    value = float(token)
    if not math.isfinite(value):
        raise ValueError(f"Unsupported non-finite JSON number: {token}")
    return value


# `abort` raises, which ends the call.
class ListenerBridgeServicer(pb2_grpc.ListenerBridgeServicer):
    def __init__(
        self,
        remote_providers_service: RemoteProvidersService,
        max_payload_bytes: int,
        read_timeout_seconds: float,
    ):
        self._remote_providers_service = remote_providers_service
        self._max_payload_bytes = max_payload_bytes
        self._read_timeout_seconds = read_timeout_seconds

    async def RegisterAgent(
        self, request: pb2.RegisterAgentRequest, context: grpc.aio.ServicerContext
    ) -> pb2.RegisterAgentResponse:
        run = await self._get_run(run_id=request.run_id, context=context)
        try:
            registration_message = RegistrationMessageModel.from_json(
                message_json=request.message_json
            )
        except ValueError as exc:
            await context.abort(
                grpc.StatusCode.INVALID_ARGUMENT,
                f"The registration message is not valid: {exc}",
            )

        registering = asyncio.create_task(
            run.listener.services.connected_agents.register(
                registration_message=registration_message
            )
        )
        # Cancel in-flight ON_REGISTERED hooks if the listener run ends or the client
        # disconnects so a stopped listener does not complete a registration.
        try:
            await asyncio.wait(
                [registering, run.finished], return_when=asyncio.FIRST_COMPLETED
            )
        finally:
            if not registering.done():
                registering.cancel()
            await asyncio.wait([registering])
            if not registering.cancelled():
                registering.exception()
        if registering.cancelled():
            await self._get_run(run_id=request.run_id, context=context)

        try:
            agent = registering.result()
        except AgentRegistrationDeniedError as exc:
            await context.abort(grpc.StatusCode.FAILED_PRECONDITION, exc.message)
        except AgentCreationError as exc:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, exc.message)
        return pb2.RegisterAgentResponse(agent_id=str(agent.agent_id))

    async def GetNextTaskMessage(
        self,
        request: pb2.GetNextTaskMessageRequest,
        context: grpc.aio.ServicerContext,
    ):
        # Not `< 0`, which lets NaN through.
        if not request.timeout_seconds >= 0:
            await context.abort(
                grpc.StatusCode.INVALID_ARGUMENT, "The timeout has to be at least 0."
            )
        run = await self._get_run(run_id=request.run_id, context=context)
        getting = asyncio.create_task(
            run.listener.services.connected_agents.get_next_task_message_sequential(
                agent_id=request.agent_id, timeout=request.timeout_seconds
            )
        )
        # A listener that has ended must not take a message with it.
        try:
            await asyncio.wait(
                [getting, run.finished], return_when=asyncio.FIRST_COMPLETED
            )
        finally:
            if not getting.done():
                getting.cancel()
            await asyncio.wait([getting])
            if not getting.cancelled():
                getting.exception()
        if getting.cancelled():
            await self._get_run(run_id=request.run_id, context=context)
        try:
            task_message = getting.result()
        except AgentNotFoundError as exc:
            await context.abort(grpc.StatusCode.NOT_FOUND, exc.message)
        if task_message is None:
            return
        payload = task_message.payload
        yield pb2.TaskMessagePart(
            header=pb2.TaskMessageHeader(
                message_json=json.dumps(task_message.to_json()).encode(),
                payload=(
                    pb2.AgentPayload(
                        filename=payload.filename, content_type=payload.content_type
                    )
                    if payload is not None
                    else None
                ),
            )
        )
        if payload is not None:
            # One that is held in memory comes as a single chunk of any size.
            async for data in payload:
                for offset in range(0, len(data), _CHUNK_SIZE):
                    yield pb2.TaskMessagePart(chunk=data[offset : offset + _CHUNK_SIZE])

    async def SubmitTaskMessage(
        self, request_iterator, context: grpc.aio.ServicerContext
    ) -> pb2.SubmitTaskMessageResponse:
        request = await read_message(
            context=context, timeout_seconds=self._read_timeout_seconds
        )
        if request is grpc.aio.EOF or request.WhichOneof("part") != "header":
            await context.abort(
                grpc.StatusCode.INVALID_ARGUMENT,
                "The first message has to be a SubmitTaskMessageHeader.",
            )
        header = request.header
        await self._get_run(run_id=header.run_id, context=context)

        if header.HasField("payload"):

            async def read_chunks():
                while (
                    request := await read_message(
                        context=context, timeout_seconds=self._read_timeout_seconds
                    )
                ) is not grpc.aio.EOF:
                    await self._get_run(run_id=header.run_id, context=context)
                    if request.WhichOneof("part") != "chunk":
                        await context.abort(
                            grpc.StatusCode.INVALID_ARGUMENT,
                            "Only the chunks of a payload can follow the header, and "
                            "only if the header announces one.",
                        )
                    yield request.chunk

            try:
                payload = await Payload.from_async_iterable(
                    read_chunks(),
                    max_size=self._max_payload_bytes,
                    filename=(
                        header.payload.filename
                        if header.payload.HasField("filename")
                        else None
                    ),
                    content_type=(
                        header.payload.content_type
                        if header.payload.HasField("content_type")
                        else None
                    ),
                )
            except PayloadTooLargeError:
                await context.abort(
                    grpc.StatusCode.RESOURCE_EXHAUSTED,
                    f"A payload can have at most {self._max_payload_bytes} bytes.",
                )
        else:
            extra = await read_message(
                context=context, timeout_seconds=self._read_timeout_seconds
            )
            if extra is not grpc.aio.EOF:
                await context.abort(
                    grpc.StatusCode.INVALID_ARGUMENT,
                    "Only the chunks of a payload can follow the header, and only "
                    "if the header announces one.",
                )
            payload = None
        # The listener may have ended meanwhile.
        run = await self._get_run(run_id=header.run_id, context=context)
        try:
            delivered = (
                await run.listener.services.connected_agents.submit_task_message(
                    agent_id=header.agent_id,
                    task_output_message=TaskOutputMessageModel.from_json(
                        message_json=header.message_json,
                        payload=payload,
                    ),
                )
            )
        except ValueError as exc:
            await context.abort(
                grpc.StatusCode.INVALID_ARGUMENT,
                f"The task output message is not valid: {exc}",
            )
        except AgentNotFoundError as exc:
            await context.abort(grpc.StatusCode.NOT_FOUND, exc.message)
        return pb2.SubmitTaskMessageResponse(delivered=delivered)

    async def ConsumeStage(
        self,
        request: pb2.ConsumeStageRequest,
        context: grpc.aio.ServicerContext,
    ):
        run = await self._get_run(run_id=request.run_id, context=context)
        metadata = None
        if request.metadata_json:
            if len(request.metadata_json) > _MAX_STAGE_METADATA_BYTES:
                await context.abort(
                    grpc.StatusCode.INVALID_ARGUMENT,
                    f"The stage metadata can have at most {_MAX_STAGE_METADATA_BYTES} "
                    "bytes.",
                )
            try:
                decoded_metadata = json.loads(
                    request.metadata_json.decode("utf-8"),
                    parse_constant=_reject_json_constant,
                    parse_float=_parse_finite_float,
                )
            except (UnicodeDecodeError, ValueError, RecursionError) as exc:
                await context.abort(
                    grpc.StatusCode.INVALID_ARGUMENT,
                    f"The stage metadata is not valid JSON: {exc}",
                )
            if not isinstance(decoded_metadata, dict):
                await context.abort(
                    grpc.StatusCode.INVALID_ARGUMENT,
                    "The stage metadata must be a JSON object.",
                )
            metadata = decoded_metadata

        consuming = asyncio.create_task(
            run.listener.services.staging.consume(
                identifier=request.identifier,
                listener_id=run.listener.listener_id,
                metadata=metadata,
            )
        )
        # Cancel stage preparation if the listener run ends or the client disconnects
        # so directory packing aborts and the reserved download slot is refunded.
        try:
            await asyncio.wait(
                [consuming, run.finished], return_when=asyncio.FIRST_COMPLETED
            )
        except BaseException:
            if not consuming.done():
                consuming.cancel()
            await asyncio.wait([consuming])
            if not consuming.cancelled() and consuming.exception() is None:
                consuming.result().close()
            raise

        if not consuming.done():
            consuming.cancel()
            await asyncio.wait([consuming])
            if not consuming.cancelled() and consuming.exception() is None:
                consuming.result().close()
            await self._get_run(run_id=request.run_id, context=context)

        if run.finished.done():
            if not consuming.cancelled() and consuming.exception() is None:
                consuming.result().close()
            await self._get_run(run_id=request.run_id, context=context)

        try:
            delivery = consuming.result()
        except StageNotFoundError:
            await context.abort(
                grpc.StatusCode.NOT_FOUND,
                "No stage matches the provided identifier.",
            )
        except InvalidStageDataError as exc:
            await context.abort(grpc.StatusCode.INVALID_ARGUMENT, exc.message)
        except (
            StageDisabledError,
            StageExhaustedError,
            StageListenerNotAllowedError,
            StageResourceMissingError,
        ) as exc:
            await context.abort(grpc.StatusCode.FAILED_PRECONDITION, exc.message)
        except StagingDatabaseError:
            # StagingService already logged it. Its message can hold database detail.
            await context.abort(
                grpc.StatusCode.INTERNAL,
                "Failed to access the stage.",
            )
        except RepositoryResourceFileSystemError:
            # StagingService already logged the underlying filesystem error.
            await context.abort(
                grpc.StatusCode.INTERNAL,
                "Failed to read the stage content.",
            )

        async with delivery:
            yield pb2.StagePart(
                header=pb2.StageHeader(
                    stage_id=str(delivery.stage_id),
                    size=delivery.size,
                    filename=delivery.filename,
                    content_type=delivery.content_type,
                    is_archive=delivery.is_archive,
                    key=delivery.key,
                )
            )
            try:
                async for data in delivery:
                    if run.finished.done():
                        await self._get_run(run_id=request.run_id, context=context)
                    for offset in range(0, len(data), _CHUNK_SIZE):
                        yield pb2.StagePart(chunk=data[offset : offset + _CHUNK_SIZE])
            except RepositoryResourceFileSystemError:
                logger.exception(
                    "Filesystem error while streaming stage '{}' for listener run '{}'.",
                    delivery.stage_id,
                    request.run_id,
                )
                await context.abort(
                    grpc.StatusCode.INTERNAL,
                    "Failed to stream the stage content.",
                )

    async def _get_run(
        self, run_id: str, context: grpc.aio.ServicerContext
    ) -> RemoteListenerRun:
        try:
            return self._remote_providers_service.get_remote_listener_run(run_id=run_id)
        except RemoteListenerRunNotFoundError as exc:
            await context.abort(grpc.StatusCode.PERMISSION_DENIED, exc.message)
