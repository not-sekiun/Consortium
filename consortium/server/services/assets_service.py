import pathlib
import uuid
from collections.abc import Awaitable, Callable, Collection
from typing import TYPE_CHECKING, Any, BinaryIO, Literal, TextIO, cast

from loguru import logger
from pydantic import JsonValue

from consortium.api.models.enums import EventType
from consortium.api.models.repository_models import AssetSort
from consortium.framework._core.logger_type import LoggerType
from consortium.framework.services.assets_service import (
    AssetsServiceProtocol,
)
from consortium.server.models.user_account_models import (
    PersistentUserAccountReferenceModel,
)
from consortium.server.objects.asset_objects import Asset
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
    from consortium.server.services.user_accounts_service import UserAccountsService


class AssetsService(AssetsServiceProtocol):
    def __init__(
        self,
        events_service: EventsService,
        repository_service: RepositoryService,
        user_accounts_service: UserAccountsService,
    ):
        self._events_service = events_service
        self._repository_service = repository_service
        # The user accounts service is used to resolve a user account ID into a stored
        # user account reference when attributing an uploading user account to an asset.
        self._user_accounts_service = user_accounts_service
        self.repository_directory_path = repository_service.repository_directory_path
        self._logger = logger.bind(
            logger_name=str(self), logger_type=LoggerType.SERVICE_LOGGER
        )
        self._logger.debug("Started {}", self)

    def __str__(self) -> str:
        return "Assets Service"

    def __repr__(self) -> str:
        return f"AssetsService(repository_service={self._repository_service!r})"

    async def _build_resource_data(
        self,
        user_account_id: str | uuid.UUID | None,
    ) -> dict[str, JsonValue]:
        # Attribution of an uploading user account is optional. When no user account ID
        # is provided (for example an asset created directly by a plugin) the reference
        # is stored as `None`. This data is persisted in the `data` field of the asset's
        # repository resource and validated against `AssetDataModel` at the API boundary.
        if user_account_id is None:
            return {"user_account": None}

        user_account = await self._user_accounts_service.get(
            user_account_id=user_account_id,
        )
        user_account_reference = PersistentUserAccountReferenceModel(
            user_account_id=str(user_account.user_account_id),
            username=user_account.username,
            role=user_account.role.name,
        )
        return {
            "user_account": user_account_reference.model_dump(mode="json"),
        }

    async def _create(
        self,
        operation: Callable[..., Awaitable[RepositoryFile | RepositoryDirectory]],
        message: str,
        user_account_id: str | uuid.UUID | None,
        event_message: str | None = None,
        **kwargs: Any,
    ) -> Asset:
        data = await self._build_resource_data(user_account_id=user_account_id)
        resource = await operation(data=data, **kwargs)
        run_async_background_task(
            coroutine=self._events_service.trigger(
                event_type=EventType.ASSET_CREATED,
                message=f"{event_message or message}: {resource.resource_id}",
                data=resource.to_json(),
            )
        )
        self._logger.debug("{}: {!r}", message, resource)
        return Asset(
            resource=resource, user_accounts_service=self._user_accounts_service
        )

    @log_and_propagate_error_on_service_method
    async def load_metadata(self) -> None:
        """Reloads the assets from the database, replacing those held in memory.

        The server calls this when it starts. Assets whose files or directories are
        missing from disk are warned about and stay loaded with `exists_on_disk` false.
        If loading fails, the assets already held in memory are kept.

        Raises:
            RepositoryResourceDataSchemaError: If a stored asset's data fails
                validation.
            RepositoryResourceFileSystemError: If a recorded path on disk cannot be
                inspected.
            RepositoryDatabaseError: If the database cannot be read.
        """
        await self._repository_service.load_metadata()
        self._logger.debug("Loaded assets repository metadata")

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
        user_account_id: str | uuid.UUID | None = None,
    ) -> Asset:
        return await self._create(
            operation=self._repository_service.create_file,
            message="Created asset file",
            event_message="Created asset",
            user_account_id=user_account_id,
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
        user_account_id: str | uuid.UUID | None = None,
    ) -> Asset:
        return await self._create(
            operation=self._repository_service.add_file,
            message="Added asset file",
            event_message="Added asset",
            user_account_id=user_account_id,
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
        user_account_id: str | uuid.UUID | None = None,
    ) -> Asset:
        return await self._create(
            operation=self._repository_service.create_directory,
            message="Created asset directory",
            user_account_id=user_account_id,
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
        user_account_id: str | uuid.UUID | None = None,
    ) -> Asset:
        return await self._create(
            operation=self._repository_service.add_directory,
            message="Added asset directory",
            user_account_id=user_account_id,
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
    ) -> Asset:
        asset = await self._repository_service.update(
            resource_id=resource_id,
            name=name,
            description=description,
        )
        run_async_background_task(
            coroutine=self._events_service.trigger(
                event_type=EventType.ASSET_UPDATED,
                message=f"Updated asset: {asset.resource_id}",
                data=asset.to_json(),
            )
        )
        self._logger.debug("Updated asset: {!r}", asset)
        return Asset(resource=asset, user_accounts_service=self._user_accounts_service)

    @log_and_propagate_error_on_service_method
    async def delete(self, resource_id: str | uuid.UUID) -> None:
        # Snapshot JSON before deletion since to_json() reads from disk
        asset = self._repository_service.get(resource_id=resource_id)
        asset_json = asset.to_json()
        await self._repository_service.delete(
            resource_id=resource_id,
        )
        run_async_background_task(
            coroutine=self._events_service.trigger(
                event_type=EventType.ASSET_DELETED,
                message=f"Deleted asset: {resource_id}",
                data=asset_json,
            )
        )
        self._logger.debug("Deleted asset: {}", str(resource_id))

    @log_and_propagate_error_on_service_method
    def get_all(
        self,
        user_account_id: str | uuid.UUID | None = None,
        ids: Collection[str | uuid.UUID] | None = None,
        id_prefix: str | None = None,
        search: str | None = None,
        sort: AssetSort = "datetime_created",
        limit: int | None = None,
        offset: int | None = None,
    ) -> list[Asset]:
        assets = self._repository_service.get_all()
        if user_account_id is not None:
            # The uploader recorded on the resource, never looked up. A value that is not
            # a UUID matches nothing, not even a record without an ID.
            wanted_id = canonicalize_uuid(value=user_account_id)
            assets = [
                asset
                for asset in assets
                if wanted_id is not None
                and (
                    reference := cast(
                        "dict[str, str] | None", asset.data.get("user_account")
                    )
                )
                and reference.get("user_account_id") == wanted_id
            ]
        assets = filter_sort_and_page_items(
            items=assets,
            get_id=lambda asset: asset.resource_id,
            get_search_texts=lambda asset: (asset.name, asset.description),
            sort_keys={
                "datetime_created": lambda asset: asset.datetime_created,
                "name": lambda asset: asset.name,
            },
            ids=ids,
            id_prefix=id_prefix,
            search=search,
            sort=sort,
            limit=limit,
            offset=offset,
        )
        self._logger.debug("Retrieved assets ({} retrieved)", len(assets))
        return [
            Asset(resource=asset, user_accounts_service=self._user_accounts_service)
            for asset in assets
        ]

    # Serializes each asset as its own `to_json` does, but reads their uploaders with one
    # query and not one for every asset.
    @log_and_propagate_error_on_service_method
    async def serialize_assets(self, assets: list[Asset]) -> list[dict[str, JsonValue]]:
        references = [
            cast("dict[str, str] | None", asset.data.get("user_account"))
            for asset in assets
        ]
        uploaders = await self._user_accounts_service.get_all(
            ids={reference["user_account_id"] for reference in references if reference}
        )
        user_accounts = {
            str(user_account.user_account_id): user_account
            for user_account in uploaders
        }
        serialized_assets = []
        for asset, reference in zip(assets, references, strict=True):
            serialized_assets.append(
                asset.to_json_with_user_account(
                    resolved_user_account=user_accounts.get(
                        reference["user_account_id"]
                    )
                    if reference
                    else None
                )
            )
        self._logger.debug("Serialized {} asset(s)", len(serialized_assets))
        return serialized_assets

    @log_and_propagate_error_on_service_method
    def get(
        self,
        resource_id: str | uuid.UUID,
    ) -> Asset:
        asset = self._repository_service.get(resource_id=resource_id)
        self._logger.debug("Retrieved asset: {!r}", asset)
        return Asset(resource=asset, user_accounts_service=self._user_accounts_service)

    def find(self, resource_id: str | uuid.UUID) -> Asset | None:
        asset = self._repository_service.find(resource_id=resource_id)
        if asset is None:
            return None
        return Asset(resource=asset, user_accounts_service=self._user_accounts_service)
