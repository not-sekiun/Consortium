import uuid
from collections.abc import Collection
from typing import TYPE_CHECKING

from loguru import logger

from consortium.api.models.repository_models import ArtifactSort, AssetSort
from consortium.framework._core.logger_type import LoggerType
from consortium.framework.services.agent_file_manager_service import (
    AgentFileManagerServiceProtocol,
)
from consortium.server.utils.error_utils import (
    log_and_propagate_error_on_service_method,
)

if TYPE_CHECKING:
    import pathlib
    from collections.abc import Generator
    from typing import BinaryIO, Literal, TextIO

    from consortium.framework.objects.agent_objects import AgentProtocol
    from consortium.server.objects.artifact_objects import Artifact
    from consortium.server.objects.asset_objects import Asset
    from consortium.server.services.artifacts_service import ArtifactsService
    from consortium.server.services.assets_service import AssetsService


class AgentFileManagerService(AgentFileManagerServiceProtocol):
    def __init__(
        self,
        agent: AgentProtocol,
        assets_service: AssetsService,
        artifacts_service: ArtifactsService,
    ) -> None:
        # The agent file manager service is the agent-facing facade over the shared
        # assets and artifacts services. Assets are the pool of uploaded files an agent
        # may read; artifacts are the files and directories an agent produces. Every
        # artifact written through this facade is attributed to the owning agent by
        # threading its agent ID into the artifacts service, which resolves it into a
        # stored agent reference.
        # Not an isolation boundary: new artifacts are attributed to the owning agent but
        # any agent can read every asset, and read, update and delete every artifact.
        # Authorization is flat role-based across peer operators with no per-resource
        # ownership checks; ownership metadata is recorded for attribution only.
        self._agent = agent
        self._assets_service = assets_service
        self._artifacts_service = artifacts_service
        self._logger = logger.bind(
            logger_name=str(self), logger_type=LoggerType.SERVICE_LOGGER
        )

    def __str__(self) -> str:
        return f"Agent File Manager Service ({self._agent})"

    def __repr__(self) -> str:
        return f"AgentFileManagerService(agent={self._agent!r})"

    @log_and_propagate_error_on_service_method
    def get_all_assets(
        self,
        user_account_id: str | uuid.UUID | None = None,
        ids: Collection[str | uuid.UUID] | None = None,
        id_prefix: str | None = None,
        search: str | None = None,
        sort: AssetSort = "datetime_created",
        limit: int | None = None,
        offset: int | None = None,
    ) -> list[Asset]:
        return self._assets_service.get_all(
            user_account_id=user_account_id,
            ids=ids,
            id_prefix=id_prefix,
            search=search,
            sort=sort,
            limit=limit,
            offset=offset,
        )

    @log_and_propagate_error_on_service_method
    def get_asset(
        self,
        asset_id: str | uuid.UUID,
    ) -> Asset:
        return self._assets_service.get(
            resource_id=asset_id,
        )

    @log_and_propagate_error_on_service_method
    def get_all_artifacts(
        self,
        agent_id: str | uuid.UUID | None = None,
        ids: Collection[str | uuid.UUID] | None = None,
        id_prefix: str | None = None,
        search: str | None = None,
        sort: ArtifactSort = "datetime_created",
        limit: int | None = None,
        offset: int | None = None,
    ) -> list[Artifact]:
        return self._artifacts_service.get_all(
            agent_id=agent_id,
            ids=ids,
            id_prefix=id_prefix,
            search=search,
            sort=sort,
            limit=limit,
            offset=offset,
        )

    @log_and_propagate_error_on_service_method
    def get_artifact(
        self,
        artifact_id: str | uuid.UUID,
    ) -> Artifact:
        return self._artifacts_service.get(
            resource_id=artifact_id,
        )

    @log_and_propagate_error_on_service_method
    def read_asset(
        self,
        asset_id: str | uuid.UUID,
        binary: bool = False,
        encoding: str = "utf-8",
        chunk_size: int | None = None,
    ) -> str | bytes | Generator[str | bytes]:
        asset = self.get_asset(asset_id=asset_id)
        # Directory assets have no single readable content stream; reading one as a file
        # is a caller error, so surface it explicitly rather than letting the missing
        # `read` attribute raise an opaque AttributeError.
        if asset.is_directory:
            raise IsADirectoryError(
                f"Asset '{asset_id}' is a directory and cannot be read as a file"
            )
        return asset.read(
            binary=binary,
            encoding=encoding,
            chunk_size=chunk_size,
        )

    @log_and_propagate_error_on_service_method
    def read_artifact(
        self,
        artifact_id: str | uuid.UUID,
        binary: bool = False,
        encoding: str = "utf-8",
        chunk_size: int | None = None,
    ) -> str | bytes | Generator[str | bytes]:
        artifact = self.get_artifact(artifact_id=artifact_id)
        if artifact.is_directory:
            raise IsADirectoryError(
                f"Artifact '{artifact_id}' is a directory and cannot be read as a file"
            )
        return artifact.read(
            binary=binary,
            encoding=encoding,
            chunk_size=chunk_size,
        )

    @log_and_propagate_error_on_service_method
    async def create_artifact_file(
        self,
        content: str | bytes | TextIO | BinaryIO,
        name: str | None = None,
        description: str = "",
    ) -> Artifact:
        return await self._artifacts_service.create_file(
            content=content,
            name=name,
            description=description,
            agent_id=self._agent.agent_id,
        )

    @log_and_propagate_error_on_service_method
    async def add_artifact_file(
        self,
        path: pathlib.Path | str,
        name: str | None = None,
        description: str = "",
        copy: bool = False,
    ) -> Artifact:
        return await self._artifacts_service.add_file(
            path=path,
            name=name,
            description=description,
            copy=copy,
            agent_id=self._agent.agent_id,
        )

    @log_and_propagate_error_on_service_method
    async def create_artifact_directory(
        self,
        content: bytes | BinaryIO | str | pathlib.Path | None = None,
        archive_file_format: Literal["zip", "tar", "gztar", "bztar", "xztar"]
        | None = None,
        name: str | None = None,
        description: str = "",
    ) -> Artifact:
        return await self._artifacts_service.create_directory(
            content=content,
            archive_file_format=archive_file_format,
            name=name,
            description=description,
            agent_id=self._agent.agent_id,
        )

    @log_and_propagate_error_on_service_method
    async def add_artifact_directory(
        self,
        path: pathlib.Path | str,
        name: str | None = None,
        description: str = "",
        copy: bool = False,
    ) -> Artifact:
        return await self._artifacts_service.add_directory(
            path=path,
            name=name,
            description=description,
            copy=copy,
            agent_id=self._agent.agent_id,
        )

    @log_and_propagate_error_on_service_method
    async def update_artifact(
        self,
        artifact_id: str | uuid.UUID,
        name: str | None = None,
        description: str | None = None,
    ) -> Artifact:
        return await self._artifacts_service.update(
            resource_id=artifact_id,
            name=name,
            description=description,
        )

    @log_and_propagate_error_on_service_method
    async def delete_artifact(self, artifact_id: str | uuid.UUID) -> None:
        await self._artifacts_service.delete(resource_id=artifact_id)
