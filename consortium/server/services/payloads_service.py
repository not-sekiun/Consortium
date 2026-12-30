import pathlib
import uuid
from collections.abc import Awaitable, Callable, Collection
from typing import Any, BinaryIO, Literal, TextIO

from loguru import logger
from pydantic import JsonValue

from consortium.api.models.repository_models import PayloadSort
from consortium.framework._core.logger_type import LoggerType
from consortium.framework.agents.base_agent_template import BaseAgentTemplate
from consortium.framework.event_hooks import EventType
from consortium.framework.services.payloads_service import (
    PayloadsServiceProtocol,
)
from consortium.server.models.agent_template_models import (
    PersistentAgentTemplateReferenceModel,
)
from consortium.server.objects.payload_objects import Payload
from consortium.server.objects.repository_objects import (
    RepositoryDirectory,
    RepositoryFile,
)
from consortium.server.remote.remote_agent_template import RemoteAgentTemplate
from consortium.server.services.agent_templates_service import AgentTemplatesService
from consortium.server.services.events_service import EventsService
from consortium.server.services.repository_service import RepositoryService
from consortium.server.utils.background_task_utils import run_async_background_task
from consortium.server.utils.collection_utils import filter_sort_and_page_items
from consortium.server.utils.error_utils import (
    log_and_propagate_error_on_service_method,
)
from consortium.server.utils.uuid_utils import normalize_uuid


class PayloadsService(PayloadsServiceProtocol):
    def __init__(
        self,
        events_service: EventsService,
        repository_service: RepositoryService,
        agent_templates_service: AgentTemplatesService,
    ):
        self._events_service = events_service
        self._repository_service = repository_service
        self._agent_templates_service = agent_templates_service
        self.repository_directory_path = repository_service.repository_directory_path
        self._logger = logger.bind(
            logger_name=str(self), logger_type=LoggerType.SERVICE_LOGGER
        )
        self._logger.debug("Started {}", self)

    def __str__(self) -> str:
        return "Payloads Service"

    def __repr__(self) -> str:
        return f"PayloadsService(repository_service={self._repository_service!r})"

    @staticmethod
    def _build_resource_data(
        agent_template: BaseAgentTemplate | RemoteAgentTemplate,
        build_parameters: dict[str, JsonValue],
        payload_data: dict[str, JsonValue] | None,
    ) -> dict[str, JsonValue]:
        # Each payload's metadata (an immutable point-in-time reference to the generating
        # agent template, its agent type, the build parameters and arbitrary payload data)
        # is persisted in the `data` field of its repository resource in the SQL database,
        # so no separate payloads metadata store is required. The template reference stores only
        # the template's label and name (not its ID, which is reissued across restarts);
        # the `Payload` wrapper resolves it to the live agent template read-time and the
        # `data` field is validated against `PayloadDataModel` at the API boundary.
        agent_template_reference = PersistentAgentTemplateReferenceModel(
            label=str(agent_template.label),
            name=agent_template.name,
        )
        return {
            "agent_template": agent_template_reference.model_dump(mode="json"),
            "agent_type": agent_template.agent_type,
            "build_parameters": build_parameters,
            "payload_data": payload_data if payload_data is not None else {},
        }

    async def _create(
        self,
        operation: Callable[..., Awaitable[RepositoryFile | RepositoryDirectory]],
        message: str,
        agent_template_id: str | uuid.UUID,
        build_parameters: dict[str, Any],
        payload_data: dict[str, JsonValue] | None,
        **kwargs: Any,
    ) -> Payload:
        agent_template = self._agent_templates_service.get(
            agent_template_id=agent_template_id,
        )
        # Validates the parameters and fills in the defaults of those left out.
        agent_generator = agent_template.create_agent_generator(
            parameters=build_parameters
        )
        data = self._build_resource_data(
            agent_template=agent_template,
            build_parameters=agent_generator.parameters,
            payload_data=payload_data,
        )
        resource = await operation(data=data, **kwargs)
        payload = Payload(
            resource=resource,
            agent_templates_service=self._agent_templates_service,
        )
        run_async_background_task(
            coroutine=self._events_service.trigger(
                event_type=EventType.PAYLOAD_CREATED,
                message=f"Created payload: {resource.resource_id}",
                data=await payload.to_json(),
            )
        )
        self._logger.debug("{} with resource ID '{}'", message, resource.resource_id)
        return payload

    @log_and_propagate_error_on_service_method
    async def load_metadata(self) -> None:
        """Reloads the payloads from the database, replacing those held in memory.

        The server calls this when it starts. Payloads whose files or directories are
        missing from disk are warned about and stay loaded with `exists_on_disk` false.
        If loading fails, the payloads already held in memory are kept.

        Raises:
            RepositoryResourceDataSchemaError: If a stored payload's data fails
                validation.
            RepositoryResourceFileSystemError: If a recorded path on disk cannot be
                inspected.
            RepositoryDatabaseError: If the database cannot be read.
        """
        await self._repository_service.load_metadata()
        self._logger.debug("Loaded payloads repository metadata")

    @log_and_propagate_error_on_service_method
    def reserve_id(self) -> uuid.UUID:
        resource_id = self._repository_service.reserve_id()
        self._logger.debug("Reserved resource ID '{}'", str(resource_id))
        return resource_id

    @log_and_propagate_error_on_service_method
    async def create_file(
        self,
        agent_template_id: str | uuid.UUID,
        build_parameters: dict[str, Any],
        content: str | bytes | TextIO | BinaryIO,
        payload_data: dict[str, Any] | None = None,
        resource_id: str | uuid.UUID | None = None,
        name: str | None = None,
        description: str = "",
    ) -> Payload:
        return await self._create(
            operation=self._repository_service.create_file,
            message="Created payload file",
            agent_template_id=agent_template_id,
            build_parameters=build_parameters,
            payload_data=payload_data,
            content=content,
            name=name,
            description=description,
            resource_id=resource_id,
        )

    @log_and_propagate_error_on_service_method
    async def add_file(
        self,
        agent_template_id: str | uuid.UUID,
        build_parameters: dict[str, Any],
        path: pathlib.Path | str,
        payload_data: dict[str, Any] | None = None,
        resource_id: str | uuid.UUID | None = None,
        name: str | None = None,
        description: str = "",
        copy: bool = False,
    ) -> Payload:
        return await self._create(
            operation=self._repository_service.add_file,
            message="Added payload file",
            agent_template_id=agent_template_id,
            build_parameters=build_parameters,
            payload_data=payload_data,
            path=path,
            copy=copy,
            name=name,
            description=description,
            resource_id=resource_id,
        )

    @log_and_propagate_error_on_service_method
    async def create_directory(
        self,
        agent_template_id: str | uuid.UUID,
        build_parameters: dict[str, Any],
        content: bytes | BinaryIO,
        payload_data: dict[str, Any] | None = None,
        resource_id: str | uuid.UUID | None = None,
        archive_file_format: Literal["zip", "tar", "gztar", "bztar", "xztar"] = "zip",
        name: str | None = None,
        description: str = "",
    ) -> Payload:
        return await self._create(
            operation=self._repository_service.create_directory,
            message="Created payload directory",
            agent_template_id=agent_template_id,
            build_parameters=build_parameters,
            payload_data=payload_data,
            content=content,
            archive_file_format=archive_file_format,
            name=name,
            description=description,
            resource_id=resource_id,
        )

    @log_and_propagate_error_on_service_method
    async def add_directory(
        self,
        agent_template_id: str | uuid.UUID,
        build_parameters: dict[str, Any],
        path: pathlib.Path | str,
        payload_data: dict[str, Any] | None = None,
        resource_id: str | uuid.UUID | None = None,
        name: str | None = None,
        description: str = "",
        copy: bool = False,
    ) -> Payload:
        return await self._create(
            operation=self._repository_service.add_directory,
            message="Added payload directory",
            agent_template_id=agent_template_id,
            build_parameters=build_parameters,
            payload_data=payload_data,
            path=path,
            copy=copy,
            name=name,
            description=description,
            resource_id=resource_id,
        )

    @log_and_propagate_error_on_service_method
    async def update(
        self,
        resource_id: str | uuid.UUID,
        name: str | None = None,
        description: str | None = None,
        agent_template_id: str | uuid.UUID | None = None,
        build_parameters: dict[str, Any] | None = None,
        payload_data: dict[str, Any] | None = None,
    ) -> Payload:
        resource_id = normalize_uuid(resource_id)

        data = None
        if agent_template_id is not None:
            # Validate the (possibly new) build parameters against the agent template and
            # confirm the agent template exists, exactly as the create methods do.
            agent_template = self._agent_templates_service.get(
                agent_template_id=agent_template_id,
            )
            agent_generator = agent_template.create_agent_generator(
                parameters=build_parameters
            )
            data = self._build_resource_data(
                agent_template=agent_template,
                build_parameters=agent_generator.parameters,
                payload_data=payload_data,
            )

        resource = await self._repository_service.update(
            resource_id=resource_id,
            name=name,
            description=description,
            data=data,
        )
        payload = Payload(
            resource=resource,
            agent_templates_service=self._agent_templates_service,
        )
        run_async_background_task(
            coroutine=self._events_service.trigger(
                event_type=EventType.PAYLOAD_UPDATED,
                message=f"Updated payload: {resource.resource_id}",
                data=await payload.to_json(),
            )
        )
        self._logger.debug("Updated payload: {}", str(resource_id))
        return payload

    @log_and_propagate_error_on_service_method
    async def delete(self, resource_id: str | uuid.UUID) -> None:
        resource_id = normalize_uuid(resource_id)

        # Snapshot payload JSON before deletion, since to_json() reads file metadata
        # (e.g. datetime_modified) that requires the file to still exist on disk.
        resource = self._repository_service.get(resource_id=resource_id)
        payload = Payload(
            resource=resource,
            agent_templates_service=self._agent_templates_service,
        )
        payload_json = await payload.to_json()

        await self._repository_service.delete(
            resource_id=resource_id,
        )
        run_async_background_task(
            coroutine=self._events_service.trigger(
                event_type=EventType.PAYLOAD_DELETED,
                message=f"Deleted payload: {resource_id}",
                data=payload_json,
            )
        )
        self._logger.debug("Deleted payload: {}", str(resource_id))

    @log_and_propagate_error_on_service_method
    def get(self, resource_id: str | uuid.UUID) -> Payload:
        resource_id = normalize_uuid(resource_id)

        resource = self._repository_service.get(resource_id=resource_id)
        self._logger.debug(
            "Retrieved payload by resource ID '{}'",
            resource_id,
        )
        return Payload(
            resource=resource,
            agent_templates_service=self._agent_templates_service,
        )

    def find(self, resource_id: str | uuid.UUID) -> Payload | None:
        resource = self._repository_service.find(resource_id=resource_id)
        if resource is None:
            return None
        return Payload(
            resource=resource,
            agent_templates_service=self._agent_templates_service,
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
        payloads = self._repository_service.get_all()
        if agent_type is not None:
            payloads = [
                payload
                for payload in payloads
                if payload.data["agent_type"] == agent_type
            ]
        payloads = filter_sort_and_page_items(
            items=payloads,
            get_id=lambda payload: payload.resource_id,
            get_search_texts=lambda payload: (payload.name, payload.description),
            sort_keys={
                "datetime_created": lambda payload: payload.datetime_created,
                "name": lambda payload: payload.name,
            },
            ids=ids,
            id_prefix=id_prefix,
            search=search,
            sort=sort,
            limit=limit,
            offset=offset,
        )
        self._logger.debug("Retrieved payloads ({} retrieved)", len(payloads))
        return [
            Payload(
                resource=payload,
                agent_templates_service=self._agent_templates_service,
            )
            for payload in payloads
        ]
