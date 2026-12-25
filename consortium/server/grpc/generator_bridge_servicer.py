import asyncio
import hashlib
import tempfile

import grpc
from google.protobuf import json_format

from consortium.framework.agents._resource_limits import SPOOL_TO_DISK_ABOVE
from consortium.server.exceptions.object_exceptions.repository_object_exceptions import (
    InvalidRepositoryDirectoryArchiveFileFormatError,
)
from consortium.server.exceptions.service_exceptions.agent_templates_service_exceptions import (
    AgentTemplateNotFoundError,
)
from consortium.server.exceptions.service_exceptions.remote_providers_service_exceptions import (
    RemoteBuildNotFoundError,
)
from consortium.server.exceptions.service_exceptions.repository_service_exceptions import (
    ResourceIDReservationNotFoundError,
)
from consortium.server.grpc.generated import (
    generator_provider_pb2 as pb2,
    generator_provider_pb2_grpc as pb2_grpc,
)
from consortium.server.remote.remote_build import RemoteBuild
from consortium.server.services.remote_providers_service import RemoteProvidersService
from consortium.server.utils.error_utils import is_domain_error


class GeneratorBridgeServicer(pb2_grpc.GeneratorBridgeServicer):
    def __init__(
        self,
        remote_providers_service: RemoteProvidersService,
        max_payload_bytes: int,
        read_timeout_seconds: float,
    ):
        self._remote_providers_service = remote_providers_service
        self._max_payload_bytes = max_payload_bytes
        self._read_timeout_seconds = read_timeout_seconds

    # `abort` raises, which ends the call.
    async def UploadPayload(self, request_iterator, context: grpc.aio.ServicerContext):
        request = await self._read_request(context=context)
        if request is grpc.aio.EOF or request.WhichOneof("part") != "header":
            await context.abort(
                grpc.StatusCode.INVALID_ARGUMENT,
                "The first message has to be an UploadPayloadHeader.",
            )
        header = request.header
        try:
            payload_data = json_format.MessageToDict(header.payload_data)
        # A `ValueError` for a number that JSON does not have, such as NaN.
        except (json_format.Error, ValueError) as exc:
            await context.abort(
                grpc.StatusCode.INVALID_ARGUMENT, f"The payload data is not JSON: {exc}"
            )
        await self._get_build(header=header, context=context)

        with tempfile.SpooledTemporaryFile(max_size=SPOOL_TO_DISK_ABOVE) as content:
            checksum = hashlib.sha256()
            size = 0
            while (request := await self._read_request(context=context)) is not (
                grpc.aio.EOF
            ):
                if request.WhichOneof("part") != "chunk":
                    await context.abort(
                        grpc.StatusCode.INVALID_ARGUMENT,
                        "Every message after the first has to be a chunk.",
                    )
                # The build may have ended meanwhile.
                await self._get_build(header=header, context=context)
                size += len(request.chunk)
                if size > self._max_payload_bytes:
                    await context.abort(
                        grpc.StatusCode.RESOURCE_EXHAUSTED,
                        f"A payload can have at most {self._max_payload_bytes} bytes.",
                    )
                checksum.update(request.chunk)
                content.write(request.chunk)
            if (
                header.HasField("sha256_hex")
                and header.sha256_hex.lower() != checksum.hexdigest()
            ):
                await context.abort(
                    grpc.StatusCode.DATA_LOSS,
                    "The content does not match its SHA-256 checksum.",
                )
            content.seek(0)
            build = await self._get_build(header=header, context=context)
            try:
                await self._remote_providers_service.create_payload(
                    build=build,
                    content=content,
                    archive_format=(
                        header.archive_format
                        if header.HasField("archive_format")
                        else None
                    ),
                    name=header.name or None,
                    description=header.description,
                    payload_data=payload_data,
                )
            except ResourceIDReservationNotFoundError:
                await context.abort(
                    grpc.StatusCode.ALREADY_EXISTS,
                    "The payload of this build has already been uploaded.",
                )
            except AgentTemplateNotFoundError:
                await context.abort(
                    grpc.StatusCode.FAILED_PRECONDITION,
                    "The template of this build is no longer registered.",
                )
            except InvalidRepositoryDirectoryArchiveFileFormatError as exc:
                await context.abort(grpc.StatusCode.INVALID_ARGUMENT, exc.message)
            except Exception as exc:
                if not is_domain_error(exc):
                    raise
                # The message may have details of the database. The service has logged it.
                await context.abort(
                    grpc.StatusCode.INTERNAL, "The server failed to store the payload."
                )
        return pb2.UploadPayloadResponse(bytes_received=size)

    async def _get_build(
        self, header: pb2.UploadPayloadHeader, context: grpc.aio.ServicerContext
    ) -> RemoteBuild:
        try:
            return self._remote_providers_service.get_remote_build(
                session_id=header.session_id,
                build_id=header.build_id,
                payload_id=header.payload_id,
            )
        except RemoteBuildNotFoundError as exc:
            await context.abort(grpc.StatusCode.PERMISSION_DENIED, exc.message)

    async def _read_request(self, context: grpc.aio.ServicerContext):
        try:
            async with asyncio.timeout(self._read_timeout_seconds):
                return await context.read()
        except TimeoutError:
            await context.abort(
                grpc.StatusCode.DEADLINE_EXCEEDED,
                f"Nothing was received for {self._read_timeout_seconds:g} seconds.",
            )
