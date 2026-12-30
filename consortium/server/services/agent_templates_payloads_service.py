import pathlib
import uuid
from collections.abc import Collection
from typing import Any, BinaryIO, Literal, TextIO

from loguru import logger

from consortium.api.models.repository_models import PayloadSort
from consortium.framework._core.logger_type import LoggerType
from consortium.framework.services.agent_templates_payloads_service import (
    AgentTemplatesPayloadsServiceProtocol,
)
from consortium.server.objects.payload_objects import Payload
from consortium.server.services.payloads_service import PayloadsService
from consortium.server.utils.error_utils import (
    log_and_propagate_error_on_service_method,
)


class AgentTemplatesPayloadsService(AgentTemplatesPayloadsServiceProtocol):
    def __init__(
        self,
        agent_template_id: str | uuid.UUID,
        payloads_service: PayloadsService,
    ) -> None:
        # Not an isolation boundary: the bound template is stamped onto payloads this
        # facade creates, but reads, updates and deletes resolve by ID across every
        # template.
        # Authorization is flat role-based across peer operators with no per-resource
        # ownership checks; ownership metadata is recorded for attribution only.
        self._payloads_service = payloads_service
        self._agent_template_id = agent_template_id
        self._logger = logger.bind(
            logger_name=str(self), logger_type=LoggerType.SERVICE_LOGGER
        )
        self._logger.debug("Started {}", self)

    def __str__(self) -> str:
        return "Agent Templates Payload Service"

    def __repr__(self) -> str:
        return (
            f"AgentTemplatesPayloadsService("
            f"payloads_service={self._payloads_service!r}, "
            f"agent_template_id={self._agent_template_id!r}"
            f")"
        )

    # @wraps copies function docstring information over to avoid rewriting it, used for
    # boilerplate forwarding methods that don't do anything meaningfully different. We
    # still need to include some docstring pointing to the forwarded method since
    # mkdocstrings' griffe analyzer only does static analysis when generating
    # documentation
    @log_and_propagate_error_on_service_method
    def reserve_id(self) -> uuid.UUID:
        return self._payloads_service.reserve_id()

    @log_and_propagate_error_on_service_method
    async def create_file(
        self,
        build_parameters: dict[str, Any],
        content: str | bytes | TextIO | BinaryIO,
        payload_data: dict[str, Any] | None = None,
        payload_id: str | uuid.UUID | None = None,
        name: str | None = None,
        description: str = "",
    ) -> Payload:
        return await self._payloads_service.create_file(
            agent_template_id=self._agent_template_id,
            build_parameters=build_parameters,
            content=content,
            payload_data=payload_data,
            resource_id=payload_id,
            name=name,
            description=description,
        )

    @log_and_propagate_error_on_service_method
    async def create_directory(
        self,
        build_parameters: dict[str, Any],
        content: bytes | BinaryIO,
        payload_data: dict[str, Any] | None = None,
        payload_id: str | uuid.UUID | None = None,
        archive_file_format: Literal["zip", "tar", "gztar", "bztar", "xztar"] = "zip",
        name: str | None = None,
        description: str = "",
    ) -> Payload:
        return await self._payloads_service.create_directory(
            agent_template_id=self._agent_template_id,
            build_parameters=build_parameters,
            content=content,
            payload_data=payload_data,
            resource_id=payload_id,
            archive_file_format=archive_file_format,
            name=name,
            description=description,
        )

    @log_and_propagate_error_on_service_method
    async def add_file(
        self,
        build_parameters: dict[str, Any],
        path: pathlib.Path | str,
        payload_data: dict[str, Any] | None = None,
        payload_id: str | uuid.UUID | None = None,
        name: str | None = None,
        description: str = "",
        copy: bool = False,
    ) -> Payload:
        return await self._payloads_service.add_file(
            agent_template_id=self._agent_template_id,
            build_parameters=build_parameters,
            path=path,
            payload_data=payload_data,
            resource_id=payload_id,
            name=name,
            description=description,
            copy=copy,
        )

    @log_and_propagate_error_on_service_method
    async def add_directory(
        self,
        build_parameters: dict[str, Any],
        path: pathlib.Path | str,
        payload_data: dict[str, Any] | None = None,
        payload_id: str | uuid.UUID | None = None,
        name: str | None = None,
        description: str = "",
        copy: bool = False,
    ) -> Payload:
        return await self._payloads_service.add_directory(
            agent_template_id=self._agent_template_id,
            build_parameters=build_parameters,
            path=path,
            payload_data=payload_data,
            resource_id=payload_id,
            name=name,
            description=description,
            copy=copy,
        )

    @log_and_propagate_error_on_service_method
    async def update(
        self,
        payload_id: str | uuid.UUID,
        name: str | None = None,
        description: str | None = None,
    ) -> Payload:
        return await self._payloads_service.update(
            resource_id=payload_id,
            name=name,
            description=description,
        )

    @log_and_propagate_error_on_service_method
    async def delete(self, payload_id: str | uuid.UUID) -> None:
        await self._payloads_service.delete(
            resource_id=payload_id,
        )

    @log_and_propagate_error_on_service_method
    def get(self, payload_id: str | uuid.UUID) -> Payload:
        return self._payloads_service.get(
            resource_id=payload_id,
        )

    @log_and_propagate_error_on_service_method
    def get_all(
        self,
        agent_type: str | None = None,
        ids: Collection[str | uuid.UUID] | None = None,
        id_prefix: str | None = None,
        search: str | None = None,
        sort: PayloadSort = "datetime_created",
        limit: int | None = None,
        offset: int | None = None,
    ) -> list[Payload]:
        return self._payloads_service.get_all(
            agent_type=agent_type,
            ids=ids,
            id_prefix=id_prefix,
            search=search,
            sort=sort,
            limit=limit,
            offset=offset,
        )
