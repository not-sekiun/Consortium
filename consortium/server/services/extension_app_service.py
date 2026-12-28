from typing import TYPE_CHECKING, Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, params, status
from loguru import logger
from starlette.types import ASGIApp, Lifespan, Receive, Scope, Send

from consortium.api.models.enums import UserPermissions
from consortium.framework._core.logger_type import LoggerType
from consortium.framework.objects.user_objects import UserProtocol
from consortium.framework.services.extension_app_service import (
    ExtensionAppServiceProtocol,
    ExtensionHttpAuthProtocol,
)
from consortium.server.objects.user_objects import User
from consortium.server.utils.error_utils import (
    log_and_propagate_error_on_service_method,
)
from consortium.server.utils.http_utils import get_logged_in_user

if TYPE_CHECKING:
    from consortium.server.services.app_service import AppService
    from consortium.server.services.authorization_service import AuthorizationService
    from consortium.server.services.users_service import UsersService


class ExtensionHttpAuth(ExtensionHttpAuthProtocol):
    def __init__(
        self,
        users_service: UsersService,
        authorization_service: AuthorizationService,
    ) -> None:
        self._users_service = users_service
        self._authorization_service = authorization_service

    def get_current_user(self, request: Request) -> User:
        user = get_logged_in_user(conn=request, users_service=self._users_service)
        if user is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Authentication required.",
            )
        return user

    def has_permission(self, user: UserProtocol, permission: UserPermissions) -> bool:
        return self._authorization_service.has_permission(
            role_id=user.role.role_id,
            permission=permission,
        )

    def require_permission(
        self, user: UserProtocol, permission: UserPermissions
    ) -> None:
        if not self.has_permission(user=user, permission=permission):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Missing required permission: {permission.value}",
            )

    def requires(self, permission: UserPermissions) -> params.Depends:
        def _authorize(
            user: Annotated[User, Depends(self.get_current_user)],
        ) -> None:
            self.require_permission(user=user, permission=permission)

        return Depends(_authorize)


class ExtensionAppService(ExtensionAppServiceProtocol):
    def __init__(
        self,
        extension_label: str,
        app_service: AppService,
        users_service: UsersService,
        authorization_service: AuthorizationService,
    ) -> None:
        self._extension_label = extension_label
        self._app_service = app_service
        # Built once per extension, so the `auth` dependencies are one stable callable
        # (FastAPI dedupes them and `dependency_overrides` matches them).
        self._auth = ExtensionHttpAuth(
            users_service=users_service,
            authorization_service=authorization_service,
        )
        self._logger = logger.bind(
            logger_name=str(self), logger_type=LoggerType.SERVICE_LOGGER
        )

    def __str__(self) -> str:
        return f"Extension App Service ({self._extension_label})"

    def __repr__(self) -> str:
        return f"ExtensionAppService(extension_label={self._extension_label!r})"

    @property
    def auth(self) -> ExtensionHttpAuth:
        return self._auth

    @log_and_propagate_error_on_service_method
    def get_openapi_schema(self) -> dict[str, Any]:
        return self._app_service.get_app().openapi()

    async def call_api(self, scope: Scope, receive: Receive, send: Send) -> None:
        await self._app_service.get_app()(scope, receive, send)

    @log_and_propagate_error_on_service_method
    def include_router(self, router: APIRouter, *, prefix: str) -> None:
        self._app_service.include_router(
            router=router, extension_label=self._extension_label, prefix=prefix
        )

    @log_and_propagate_error_on_service_method
    def mount(
        self,
        path: str,
        app: ASGIApp,
        *,
        auth: Literal["required", "public", "application"] = "required",
        lifespan: Lifespan | None = None,
    ) -> None:
        self._app_service.mount(
            path=path,
            app=app,
            extension_label=self._extension_label,
            auth=auth,
            lifespan=lifespan,
        )
