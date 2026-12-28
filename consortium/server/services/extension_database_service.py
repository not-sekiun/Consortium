from typing import TYPE_CHECKING, Any

from sqlalchemy.ext.asyncio import AsyncEngine

from consortium.framework.services.extension_database_service import (
    ExtensionDatabaseServiceProtocol,
)

if TYPE_CHECKING:
    from consortium.server.services.database_service import DatabaseService
    from consortium.server.services.extension_store_service import ExtensionStoreService


class ExtensionDatabaseService(ExtensionDatabaseServiceProtocol):
    def __init__(
        self,
        namespace: str,
        extension_store_service: ExtensionStoreService,
        database_service: DatabaseService,
    ) -> None:
        self._namespace = namespace
        self._extension_store_service = extension_store_service
        self._database_service = database_service

    def __str__(self) -> str:
        return f"Extension Database Service ({self._namespace})"

    def __repr__(self) -> str:
        return f"ExtensionDatabaseService(namespace={self._namespace!r})"

    @property
    def namespace(self) -> str:
        return self._namespace

    async def get(self, collection: str, key: str, default: Any = None) -> Any:
        return await self._extension_store_service.get(
            self._namespace, collection, key, default
        )

    async def put(self, collection: str, key: str, value: Any) -> None:
        await self._extension_store_service.put(self._namespace, collection, key, value)

    async def delete(self, collection: str, key: str) -> bool:
        return await self._extension_store_service.delete(
            self._namespace, collection, key
        )

    async def get_all(
        self, collection: str, key_prefix: str | None = None
    ) -> dict[str, Any]:
        return await self._extension_store_service.get_all(
            self._namespace, collection, key_prefix
        )

    async def get_all_collections(self) -> list[str]:
        return await self._extension_store_service.get_all_collections(self._namespace)

    async def clear_collection(self, collection: str) -> int:
        return await self._extension_store_service.clear_collection(
            self._namespace, collection
        )

    @property
    def engine(self) -> AsyncEngine:
        return self._database_service.engine
