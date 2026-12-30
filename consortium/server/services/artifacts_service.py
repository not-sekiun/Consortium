import pathlib
import uuid
from collections.abc import Awaitable, Callable, Collection
from typing import TYPE_CHECKING, Any, BinaryIO, Literal, TextIO, cast

from loguru import logger
from pydantic import JsonValue

from consortium.api.models.enums import EventType
from consortium.api.models.repository_models import ArtifactSort
from consortium.framework._core.logger_type import LoggerType
from consortium.framework.services.artifacts_service import (
    ArtifactsServiceProtocol,
)
from consortium.server.models.listener_and_agent_reference_models import (
    PersistentAgentReferenceModel,
)
from consortium.server.objects.artifact_objects import Artifact
from consortium.server.objects.repository_objects import (
    RepositoryDirectory,
    RepositoryFile,
)
from consortium.server.services.events_service import EventsService
from consortium.server.services.repository_service import RepositoryService
from consortium.server.utils.background_task_utils import run_async_background_task
from consortium.server.utils.collection_utils import filter_sort_and_page_items
from consortium.server.utils.error_utils import (
    log_and_propagate_error_on_service_method,
)
from consortium.server.utils.uuid_utils import canonicalize_uuid

if TYPE_CHECKING:
    from consortium.server.services.agents_service import AgentsService


class ArtifactsService(ArtifactsServiceProtocol):
    def __init__(
        self,
        events_service: EventsService,
        repository_service: RepositoryService,
        agents_service: AgentsService,
    ):
        self._events_service = events_service
        self._repository_service = repository_service
        # The agents service is used to resolve an agent ID into a stored agent reference
        # when attributing a producing agent to an artifact.
        self._agents_service = agents_service
        self.repository_directory_path = repository_service.repository_directory_path
        self._logger = logger.bind(
            logger_name=str(self), logger_type=LoggerType.SERVICE_LOGGER
        )
        self._logger.debug("Started {}", self)

    def __str__(self) -> str:
        return "Artifacts Service"

    def __repr__(self) -> str:
        return f"ArtifactsService(repository_service={self._repository_service!r})"

    def _build_resource_data(
        self,
        agent_id: str | uuid.UUID | None,
    ) -> dict[str, JsonValue]:
        # Attribution of a producing agent is optional. When no agent ID is provided (for
        # example an artifact created directly by a plugin rather than through the agent
        # file manager service) the reference is stored as `None`. This data is persisted
        # in the `data` field of the artifact's repository resource and validated against
        # `ArtifactDataModel` at the API boundary.
        if agent_id is None:
            return {"agent": None}

        agent = self._agents_service.get(agent_id=agent_id)
        agent_reference = PersistentAgentReferenceModel(
            agent_id=str(agent.agent_id),
            name=agent.name,
            agent_type=agent.agent_type,
        )
        return {"agent": agent_reference.model_dump(mode="json")}

    async def _create(
        self,
        operation: Callable[..., Awaitable[RepositoryFile | RepositoryDirectory]],
        message: str,
        agent_id: str | uuid.UUID | None,
        event_message: str | None = None,
        **kwargs: Any,
    ) -> Artifact:
        data = self._build_resource_data(agent_id=agent_id)
        resource = await operation(data=data, **kwargs)
        run_async_background_task(
            coroutine=self._events_service.trigger(
                event_type=EventType.ARTIFACT_CREATED,
                message=f"{event_message or message}: {resource.resource_id}",
                data=resource.to_json(),
            )
        )
        self._logger.debug("{}: {!r}", message, resource)
        return Artifact(resource=resource, agents_service=self._agents_service)

    @log_and_propagate_error_on_service_method
    async def load_metadata(self) -> None:
        """Reloads the artifacts from the database, replacing those held in memory.

        The server calls this when it starts. Artifacts whose files or directories are
        missing from disk are warned about and stay loaded with `exists_on_disk` false.
        If loading fails, the artifacts already held in memory are kept.

        Raises:
            RepositoryResourceDataSchemaError: If a stored artifact's data fails
                validation.
            RepositoryResourceFileSystemError: If a recorded path on disk cannot be
                inspected.
            RepositoryDatabaseError: If the database cannot be read.
        """
        await self._repository_service.load_metadata()
        self._logger.debug("Loaded artifacts repository metadata")

    @log_and_propagate_error_on_service_method
    def reserve_id(self) -> uuid.UUID:
        resource_id = self._repository_service.reserve_id()
        self._logger.debug("Reserved resource ID '{}'", str(resource_id))
        return resource_id

    @log_and_propagate_error_on_service_method
    async def create_file(
        self,
        content: str | bytes | TextIO | BinaryIO,
        name: str | None = None,
        description: str = "",
        resource_id: str | uuid.UUID | None = None,
        agent_id: str | uuid.UUID | None = None,
    ) -> Artifact:
        return await self._create(
            operation=self._repository_service.create_file,
            message="Created artifact file",
            event_message="Created artifact",
            agent_id=agent_id,
            content=content,
            name=name,
            description=description,
            resource_id=resource_id,
        )

    @log_and_propagate_error_on_service_method
    async def add_file(
        self,
        path: pathlib.Path | str,
        name: str | None = None,
        description: str = "",
        resource_id: str | uuid.UUID | None = None,
        copy: bool = False,
        agent_id: str | uuid.UUID | None = None,
    ) -> Artifact:
        return await self._create(
            operation=self._repository_service.add_file,
            message="Added artifact file",
            event_message="Added artifact",
            agent_id=agent_id,
            path=path,
            copy=copy,
            name=name,
            description=description,
            resource_id=resource_id,
        )

    @log_and_propagate_error_on_service_method
    async def create_directory(
        self,
        content: bytes | BinaryIO | str | pathlib.Path | None = None,
        archive_file_format: Literal["zip", "tar", "gztar", "bztar", "xztar"]
        | None = None,
        name: str | None = None,
        description: str = "",
        resource_id: str | uuid.UUID | None = None,
        agent_id: str | uuid.UUID | None = None,
    ) -> Artifact:
        return await self._create(
            operation=self._repository_service.create_directory,
            message="Created artifact directory",
            agent_id=agent_id,
            content=content,
            archive_file_format=archive_file_format,
            name=name,
            description=description,
            resource_id=resource_id,
        )

    @log_and_propagate_error_on_service_method
    async def add_directory(
        self,
        path: pathlib.Path | str,
        name: str | None = None,
        description: str = "",
        resource_id: str | uuid.UUID | None = None,
        copy: bool = False,
        agent_id: str | uuid.UUID | None = None,
    ) -> Artifact:
        return await self._create(
            operation=self._repository_service.add_directory,
            message="Added artifact directory",
            agent_id=agent_id,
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
    ) -> Artifact:
        artifact = await self._repository_service.update(
            resource_id=resource_id,
            name=name,
            description=description,
        )
        run_async_background_task(
            coroutine=self._events_service.trigger(
                event_type=EventType.ARTIFACT_UPDATED,
                message=f"Updated artifact: {artifact.resource_id}",
                data=artifact.to_json(),
            )
        )
        self._logger.debug("Updated artifact: {!r}", artifact)
        return Artifact(resource=artifact, agents_service=self._agents_service)

    @log_and_propagate_error_on_service_method
    async def delete(self, resource_id: str | uuid.UUID) -> None:
        # Snapshot JSON before deletion since to_json() reads from disk
        artifact = self._repository_service.get(resource_id=resource_id)
        artifact_json = artifact.to_json()
        await self._repository_service.delete(
            resource_id=resource_id,
        )
        run_async_background_task(
            coroutine=self._events_service.trigger(
                event_type=EventType.ARTIFACT_DELETED,
                message=f"Deleted artifact: {resource_id}",
                data=artifact_json,
            )
        )
        self._logger.debug("Deleted artifact: {}", str(resource_id))

    @log_and_propagate_error_on_service_method
    def get_all(
        self,
        agent_id: str | uuid.UUID | None = None,
        ids: Collection[str | uuid.UUID] | None = None,
        id_prefix: str | None = None,
        search: str | None = None,
        sort: ArtifactSort = "datetime_created",
        limit: int | None = None,
        offset: int | None = None,
    ) -> list[Artifact]:
        artifacts = self._repository_service.get_all()
        if agent_id is not None:
            # The agent recorded on the resource, never looked up. A value that is not
            # a UUID matches nothing, not even a record without an ID.
            wanted_id = canonicalize_uuid(value=agent_id)
            artifacts = [
                artifact
                for artifact in artifacts
                if wanted_id is not None
                and (
                    reference := cast(
                        "dict[str, str] | None", artifact.data.get("agent")
                    )
                )
                and reference.get("agent_id") == wanted_id
            ]
        artifacts = filter_sort_and_page_items(
            items=artifacts,
            get_id=lambda artifact: artifact.resource_id,
            get_search_texts=lambda artifact: (artifact.name, artifact.description),
            sort_keys={
                "datetime_created": lambda artifact: artifact.datetime_created,
                "name": lambda artifact: artifact.name,
            },
            ids=ids,
            id_prefix=id_prefix,
            search=search,
            sort=sort,
            limit=limit,
            offset=offset,
        )
        self._logger.debug("Retrieved artifacts ({} retrieved)", len(artifacts))
        return [
            Artifact(resource=artifact, agents_service=self._agents_service)
            for artifact in artifacts
        ]

    @log_and_propagate_error_on_service_method
    def get(
        self,
        resource_id: str | uuid.UUID,
    ) -> Artifact:
        artifact = self._repository_service.get(resource_id=resource_id)
        self._logger.debug("Retrieved artifact: {!r}", artifact)
        return Artifact(resource=artifact, agents_service=self._agents_service)
