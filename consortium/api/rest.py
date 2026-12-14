"""Typed client for the Consortium server's REST API (`/api`).

Every method returns the wire model the matching route declares in
`consortium.api.models`; a response that does not validate raises
`RestAPIProtocolError`.
"""

import functools
import time
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from types import TracebackType
from typing import IO, Any, Literal, NoReturn, Self

import aiohttp
from loguru import logger
from pydantic import JsonValue, SecretStr, TypeAdapter, ValidationError

from consortium.api._lifecycle import complete_cleanup
from consortium.api.exceptions import (
    InvalidRestAPICredentialsError,
    InvalidServerRestAPILoginResponseError,
    RestAPIAlreadyLoggedInError,
    RestAPIConnectionError,
    RestAPINotLoggedInError,
    RestAPIOperationError,
    RestAPIProtocolError,
)
from consortium.api.models.agent_generator_models import AgentGeneratorModel
from consortium.api.models.agent_models import AgentModel
from consortium.api.models.agent_template_models import AgentTemplateModel
from consortium.api.models.listener_models import ListenerModel
from consortium.api.models.listener_template_models import ListenerTemplateModel
from consortium.api.models.repository_models import (
    ArtifactModel,
    AssetModel,
    PayloadModel,
)
from consortium.api.models.role_models import RoleModel
from consortium.api.models.server_models import ReleaseModel, ServerConfigResponseModel
from consortium.api.models.task_models import TaskModel
from consortium.api.models.user_account_models import UserAccountModel
from consortium.api.models.user_models import UserModel
from consortium.api.models.websocket_ticket_models import WebsocketTicketModel

# The `logger_type` this transport's log records are bound with.
_LOGGER_TYPE = "CLIENT_REST_API_LOGGER"

_LISTENER_TEMPLATE_LIST = TypeAdapter(list[ListenerTemplateModel])
_LISTENER_LIST = TypeAdapter(list[ListenerModel])
_AGENT_TEMPLATE_LIST = TypeAdapter(list[AgentTemplateModel])
_AGENT_GENERATOR_LIST = TypeAdapter(list[AgentGeneratorModel])
_AGENT_LIST = TypeAdapter(list[AgentModel])
_TASK_LIST = TypeAdapter(list[TaskModel])
_USER_LIST = TypeAdapter(list[UserModel])
_USER_ACCOUNT_LIST = TypeAdapter(list[UserAccountModel])
_ROLE_LIST = TypeAdapter(list[RoleModel])
_ASSET_LIST = TypeAdapter(list[AssetModel])
_ARTIFACT_LIST = TypeAdapter(list[ArtifactModel])
_PAYLOAD_LIST = TypeAdapter(list[PayloadModel])


@functools.cache
def _type_adapter[T](response_type: type[T]) -> TypeAdapter[T]:
    return TypeAdapter(response_type)


_HTTP_RESPONSE_LOG_FORMATS = {
    category: f"<bold><blue>{{}}</></> {{}} <bold><{color}>{{}} {{}}</></> {{}} {{}}"
    for category, color in (
        (1, "cyan"),
        (2, "green"),
        (3, "cyan"),
        (4, "yellow"),
        (5, "red"),
    )
}

# Bound repository transfers by socket inactivity rather than total elapsed duration so
# large uploads/downloads on slow links do not time out while still progressing.
_RESOURCE_TRANSFER_TIMEOUT = aiohttp.ClientTimeout(
    total=None,
    sock_connect=30,
    sock_read=600,
)


class RestAPI:
    def __init__(
        self,
        username: str,
        password: SecretStr,
        remote_host: str,
        remote_port: int,
    ):
        self.username = username
        self.password = password
        self.remote_host = remote_host
        self.remote_port = remote_port

        self.logged_in = False
        self.json_web_token: str | None = None

        self._logger = logger.bind(logger_name=str(self), logger_type=_LOGGER_TYPE)
        self._api_base_url = f"http://{self.remote_host}:{self.remote_port}/api"
        self._session: aiohttp.ClientSession | None = None

    def __str__(self) -> str:
        return f"Client RestAPI ({self.remote_host}:{self.remote_port})"

    def __repr__(self) -> str:
        return (
            f"RestAPI("
            f"username={self.username!r}, "
            f"password={self.password!r}, "
            f"remote_host={self.remote_host!r}, "
            f"remote_port={self.remote_port!r}"
            f")"
        )

    async def __aenter__(self) -> Self:
        await self.connect()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        try:
            await self.disconnect()
        except Exception as cleanup_error:
            if exc_val is not None:
                exc_val.add_note(f"REST API disconnect also failed: {cleanup_error}")
                return
            raise

    async def connect(self) -> None:
        if self.logged_in:
            raise RestAPIAlreadyLoggedInError(
                remote_host=self.remote_host,
                remote_port=self.remote_port,
                username=self.username,
            )

        if self._session is None or getattr(self._session, "closed", False) is True:
            self._session = aiohttp.ClientSession()

        try:
            async with self._request(
                method="POST",
                path="/login",
                authenticated=False,
                data={
                    "username": self.username,
                    "password": self.password.get_secret_value(),
                },
                timeout=aiohttp.ClientTimeout(total=10),
            ) as response:
                try:
                    response_json = await response.json()
                except (aiohttp.ContentTypeError, ValueError) as exc:
                    raise InvalidServerRestAPILoginResponseError(
                        remote_host=self.remote_host,
                        remote_port=self.remote_port,
                        username=self.username,
                        status_code=response.status,
                    ) from exc
                if (
                    response.status != 200
                    or not isinstance(response_json, dict)
                    or response_json.get("token_type") != "bearer"
                    or not isinstance(response_json.get("access_token"), str)
                    or not response_json["access_token"]
                ):
                    raise InvalidServerRestAPILoginResponseError(
                        remote_host=self.remote_host,
                        remote_port=self.remote_port,
                        username=self.username,
                        status_code=response.status,
                    )
        except BaseException as exc:
            login_error: BaseException = exc
            if isinstance(exc, RestAPIOperationError) and exc.status_code == 401:
                login_error = InvalidRestAPICredentialsError(
                    remote_host=self.remote_host,
                    remote_port=self.remote_port,
                    username=self.username,
                )
            try:
                await self.close()
            except Exception as cleanup_error:
                login_error.add_note(f"Local REST cleanup also failed: {cleanup_error}")
            if login_error is not exc:
                raise login_error from None
            raise

        self.json_web_token = response_json["access_token"]
        self._session.headers.update({"Authorization": f"Bearer {self.json_web_token}"})
        self.logged_in = True

    async def close(self) -> None:
        self.logged_in = False
        self.json_web_token = None
        session, self._session = self._session, None
        if session is not None:
            session.headers.pop("Authorization", None)
            if getattr(session, "closed", False) is not True:
                await complete_cleanup(session.close())

    async def disconnect(self) -> None:
        try:
            if self.logged_in:
                try:
                    await self.logout()
                except RestAPIConnectionError:
                    pass
                except RestAPIOperationError as exc:
                    if exc.status_code != 401:
                        raise
        finally:
            await self.close()

    async def logout(self) -> None:
        await self._post("/logout")

    async def logout_user_by_user_id(self, user_id: str) -> None:
        await self._post(f"/logout/user/{user_id}")

    async def logout_user_account_by_user_account_id(
        self, user_account_id: str
    ) -> None:
        await self._post(f"/logout/user-account/{user_account_id}")

    async def issue_websocket_ticket(self) -> WebsocketTicketModel:
        return await self._request_model("POST", "/ws/ticket", WebsocketTicketModel)

    async def get_server_release(self) -> ReleaseModel:
        return await self._request_model("GET", "/server/release", ReleaseModel)

    async def get_server_config(self) -> ServerConfigResponseModel:
        return await self._request_model(
            "GET", "/server/config", ServerConfigResponseModel
        )

    async def get_all_listener_templates(self) -> list[ListenerTemplateModel]:
        return await self._request_model(
            "GET", "/listener-templates/all", _LISTENER_TEMPLATE_LIST
        )

    async def get_listener_template_by_listener_template_id(
        self,
        listener_template_id: str,
    ) -> ListenerTemplateModel:
        return await self._request_model(
            "GET",
            f"/listener-templates/{listener_template_id}",
            ListenerTemplateModel,
        )

    async def create_listener_through_listener_template_by_listener_template_id(
        self,
        listener_template_id: str,
        listener_template_option_values: dict[str, JsonValue],
        name: str | None = None,
        description: str = "",
    ) -> ListenerModel:
        # Keep display metadata outside `options` so templates may declare options
        # named `name` or `description` without colliding.
        return await self._request_model(
            "POST",
            f"/listener-templates/{listener_template_id}",
            ListenerModel,
            json={
                "options": listener_template_option_values,
                "name": name,
                "description": description,
            },
        )

    async def get_all_listeners(self) -> list[ListenerModel]:
        return await self._request_model("GET", "/listeners/all", _LISTENER_LIST)

    async def get_listener_by_listener_id(
        self,
        listener_id: str,
        limit: int | None = None,
        offset: int | None = None,
    ) -> ListenerModel:
        return await self._request_model(
            "GET",
            f"/listeners/{listener_id}",
            ListenerModel,
            params=self._build_event_log_params(limit, offset),
        )

    async def update_listener_by_listener_id(
        self,
        listener_id: str,
        new_listener_attributes: dict[str, JsonValue],
    ) -> ListenerModel:
        return await self._request_model(
            "PATCH",
            f"/listeners/{listener_id}",
            ListenerModel,
            json=new_listener_attributes,
        )

    async def delete_listener_by_listener_id(self, listener_id: str) -> None:
        await self._delete(f"/listeners/{listener_id}")

    async def start_listener_by_listener_id(self, listener_id: str) -> ListenerModel:
        return await self._request_model(
            "POST", f"/listeners/{listener_id}/start", ListenerModel
        )

    async def stop_listener_by_listener_id(self, listener_id: str) -> ListenerModel:
        return await self._request_model(
            "POST", f"/listeners/{listener_id}/stop", ListenerModel
        )

    async def cancel_listener_by_listener_id(self, listener_id: str) -> ListenerModel:
        return await self._request_model(
            "POST", f"/listeners/{listener_id}/cancel", ListenerModel
        )

    async def get_all_agent_templates(self) -> list[AgentTemplateModel]:
        return await self._request_model(
            "GET", "/agent-templates/all", _AGENT_TEMPLATE_LIST
        )

    async def get_agent_template_by_agent_template_id(
        self,
        agent_template_id: str,
    ) -> AgentTemplateModel:
        return await self._request_model(
            "GET", f"/agent-templates/{agent_template_id}", AgentTemplateModel
        )

    async def create_agent_generator_through_agent_template_by_agent_template_id(
        self,
        agent_template_id: str,
        agent_template_option_values: dict[str, JsonValue],
        name: str | None = None,
        description: str = "",
    ) -> AgentGeneratorModel:
        # Keep display metadata outside `options` so templates may declare options
        # named `name` or `description` without colliding.
        return await self._request_model(
            "POST",
            f"/agent-templates/{agent_template_id}",
            AgentGeneratorModel,
            json={
                "options": agent_template_option_values,
                "name": name,
                "description": description,
            },
        )

    async def get_all_agent_generators(self) -> list[AgentGeneratorModel]:
        return await self._request_model(
            "GET", "/agent-generators/all", _AGENT_GENERATOR_LIST
        )

    async def get_agent_generator_by_agent_generator_id(
        self,
        agent_generator_id: str,
        limit: int | None = None,
        offset: int | None = None,
    ) -> AgentGeneratorModel:
        return await self._request_model(
            "GET",
            f"/agent-generators/{agent_generator_id}",
            AgentGeneratorModel,
            params=self._build_event_log_params(limit, offset),
        )

    async def update_agent_generator_by_agent_generator_id(
        self,
        agent_generator_id: str,
        new_agent_generator_attributes: dict[str, JsonValue],
    ) -> AgentGeneratorModel:
        return await self._request_model(
            "PATCH",
            f"/agent-generators/{agent_generator_id}",
            AgentGeneratorModel,
            json=new_agent_generator_attributes,
        )

    async def delete_agent_generator_by_agent_generator_id(
        self,
        agent_generator_id: str,
    ) -> None:
        await self._delete(f"/agent-generators/{agent_generator_id}")

    async def start_agent_generator_by_agent_generator_id(
        self,
        agent_generator_id: str,
    ) -> None:
        await self._post(f"/agent-generators/{agent_generator_id}/start")

    async def stop_agent_generator_by_agent_generator_id(
        self,
        agent_generator_id: str,
    ) -> None:
        await self._post(f"/agent-generators/{agent_generator_id}/stop")

    async def cancel_agent_generator_by_agent_generator_id(
        self,
        agent_generator_id: str,
    ) -> None:
        await self._post(f"/agent-generators/{agent_generator_id}/cancel")

    async def get_all_agents(self) -> list[AgentModel]:
        return await self._request_model("GET", "/agents/all", _AGENT_LIST)

    async def get_agent_by_agent_id(self, agent_id: str) -> AgentModel:
        return await self._request_model("GET", f"/agents/{agent_id}", AgentModel)

    async def update_agent_by_agent_id(
        self,
        agent_id: str,
        new_agent_attributes: dict[str, JsonValue],
    ) -> AgentModel:
        return await self._request_model(
            "PATCH", f"/agents/{agent_id}", AgentModel, json=new_agent_attributes
        )

    async def delete_agent_by_agent_id(self, agent_id: str) -> None:
        await self._delete(f"/agents/{agent_id}")

    async def task_agent_by_agent_id(
        self,
        agent_id: str,
        command: str,
        arguments: dict[str, JsonValue],
    ) -> TaskModel:
        return await self._request_model(
            "POST",
            f"/agents/{agent_id}/tasks",
            TaskModel,
            json={"command": command, "arguments": arguments},
        )

    async def get_all_agent_tasks(
        self,
        agent_id: str | None = None,
        status: Literal["QUEUED", "RUNNING", "SUCCEEDED", "FAILED", "ERRORED"]
        | None = None,
    ) -> list[TaskModel]:
        params: dict[str, str] = {}
        if agent_id is not None:
            params["agent_id"] = agent_id
        if status is not None:
            params["status"] = status
        if params:
            return await self._request_model(
                "GET", "/tasks/all", _TASK_LIST, params=params
            )
        return await self._request_model("GET", "/tasks/all", _TASK_LIST)

    async def get_agent_task_by_task_id(
        self,
        task_id: str,
        limit: int | None = None,
        offset: int | None = None,
    ) -> TaskModel:
        return await self._request_model(
            "GET",
            f"/tasks/{task_id}",
            TaskModel,
            params=self._build_event_log_params(limit, offset),
        )

    async def delete_task_by_task_id(self, task_id: str) -> None:
        await self._delete(f"/tasks/{task_id}")

    async def get_user_info_by_user_id(self, user_id: str) -> UserModel:
        return await self._request_model("GET", f"/users/{user_id}", UserModel)

    async def get_own_user_info(self) -> UserModel:
        return await self._request_model("GET", "/users/me", UserModel)

    async def get_all_users_info(self) -> list[UserModel]:
        return await self._request_model("GET", "/users/all", _USER_LIST)

    async def update_own_user_display_name(self, display_name: str) -> UserModel:
        return await self._request_model(
            "PATCH",
            "/users/me",
            UserModel,
            json={"display_name": display_name},
        )

    async def update_user_display_name_by_user_id(
        self,
        user_id: str,
        display_name: str,
    ) -> UserModel:
        return await self._request_model(
            "PATCH",
            f"/users/{user_id}",
            UserModel,
            json={"display_name": display_name},
        )

    async def get_all_user_accounts(self) -> list[UserAccountModel]:
        return await self._request_model(
            "GET", "/user-accounts/all", _USER_ACCOUNT_LIST
        )

    async def get_own_user_account(self) -> UserAccountModel:
        return await self._request_model("GET", "/user-accounts/me", UserAccountModel)

    async def get_user_account_by_user_account_id(
        self, user_account_id: str
    ) -> UserAccountModel:
        return await self._request_model(
            "GET", f"/user-accounts/{user_account_id}", UserAccountModel
        )

    async def create_user_account(
        self,
        username: str,
        password: SecretStr,
        role_id: str,
    ) -> UserAccountModel:
        return await self._request_model(
            "POST",
            "/user-accounts",
            UserAccountModel,
            json={
                "username": username,
                "password": password.get_secret_value(),
                "role_id": role_id,
            },
        )

    async def update_own_user_account(
        self,
        username: str | None = None,
        old_password: SecretStr | None = None,
        new_password: SecretStr | None = None,
    ) -> UserAccountModel:
        if (old_password is None) != (new_password is None):
            raise ValueError(
                "Both old_password and new_password must be provided together."
            )
        payload: dict[str, JsonValue] = {}
        if username is not None:
            payload["username"] = username
        if old_password is not None and new_password is not None:
            payload["password"] = {
                "old_password": old_password.get_secret_value(),
                "new_password": new_password.get_secret_value(),
            }
        return await self._request_model(
            "PATCH", "/user-accounts/me", UserAccountModel, json=payload
        )

    async def update_user_account_by_user_account_id(
        self,
        user_account_id: str,
        username: str | None = None,
        password: SecretStr | None = None,
        role_id: str | None = None,
    ) -> UserAccountModel:
        payload: dict[str, JsonValue] = {}
        if username is not None:
            payload["username"] = username
        if password is not None:
            payload["password"] = password.get_secret_value()
        if role_id is not None:
            payload["role_id"] = role_id
        return await self._request_model(
            "PATCH",
            f"/user-accounts/{user_account_id}",
            UserAccountModel,
            json=payload,
        )

    async def delete_user_account_by_user_account_id(
        self, user_account_id: str
    ) -> None:
        await self._delete(f"/user-accounts/{user_account_id}")

    async def get_all_roles(self) -> list[RoleModel]:
        return await self._request_model("GET", "/roles/all", _ROLE_LIST)

    async def create_role(
        self,
        name: str,
        description: str,
        permissions: list[str],
    ) -> RoleModel:
        return await self._request_model(
            "POST",
            "/roles",
            RoleModel,
            json={"name": name, "description": description, "permissions": permissions},
        )

    async def get_role_by_role_id(self, role_id: str) -> RoleModel:
        return await self._request_model("GET", f"/roles/{role_id}", RoleModel)

    async def update_role_by_role_id(
        self,
        role_id: str,
        name: str | None = None,
        description: str | None = None,
        permissions: list[str] | None = None,
    ) -> RoleModel:
        payload: dict[str, JsonValue] = {}
        if name is not None:
            payload["name"] = name
        if description is not None:
            payload["description"] = description
        if permissions is not None:
            payload["permissions"] = list(permissions)
        return await self._request_model(
            "PATCH", f"/roles/{role_id}", RoleModel, json=payload
        )

    async def delete_role_by_role_id(self, role_id: str) -> None:
        await self._delete(f"/roles/{role_id}")

    async def get_all_assets(self) -> list[AssetModel]:
        return await self._request_model("GET", "/assets/all", _ASSET_LIST)

    async def get_asset_by_resource_id(
        self,
        resource_id: str,
    ) -> AssetModel:
        return await self._request_model("GET", f"/assets/{resource_id}", AssetModel)

    async def update_asset_by_resource_id(
        self,
        resource_id: str,
        new_asset_attributes: dict[str, JsonValue],
    ) -> AssetModel:
        return await self._request_model(
            "PATCH",
            f"/assets/{resource_id}",
            AssetModel,
            json=new_asset_attributes,
        )

    async def delete_asset_by_resource_id(self, resource_id: str) -> None:
        await self._delete(f"/assets/{resource_id}")

    def download_asset_by_resource_id(
        self,
        resource_id: str,
        maximum_chunk_size: int = 1024,
    ) -> AsyncGenerator[bytes]:
        return self._stream_download_response(
            path=f"/assets/download/{resource_id}",
            maximum_chunk_size=maximum_chunk_size,
        )

    async def upload_asset(
        self,
        file_object: IO,
        is_directory: bool,
        name: str = "",
        description: str = "",
        asset_directory_archive_file_format: Literal[
            ".zip",
            ".tar",
            ".tar.gz",
            ".tar.bz2",
            ".tar.xz",
        ]
        | None = None,
    ) -> AssetModel:
        form_data: dict[str, Any] = {
            "file": file_object,
            "is_directory": str(is_directory).lower(),
            "name": name,
            "description": description,
        }
        # Omit `directory_archive_file_format` when unset so FastAPI does not reject
        # an empty string against its archive-extension Literal.
        if asset_directory_archive_file_format is not None:
            form_data["directory_archive_file_format"] = (
                asset_directory_archive_file_format
            )

        return await self._request_model(
            "POST",
            "/assets/upload",
            AssetModel,
            data=form_data,
            timeout=_RESOURCE_TRANSFER_TIMEOUT,
        )

    async def get_all_artifacts(self) -> list[ArtifactModel]:
        return await self._request_model("GET", "/artifacts/all", _ARTIFACT_LIST)

    async def get_artifact_by_resource_id(
        self,
        resource_id: str,
    ) -> ArtifactModel:
        return await self._request_model(
            "GET", f"/artifacts/{resource_id}", ArtifactModel
        )

    async def update_artifact_by_resource_id(
        self,
        resource_id: str,
        new_artifact_attributes: dict[str, JsonValue],
    ) -> ArtifactModel:
        return await self._request_model(
            "PATCH",
            f"/artifacts/{resource_id}",
            ArtifactModel,
            json=new_artifact_attributes,
        )

    async def delete_artifact_by_resource_id(self, resource_id: str) -> None:
        await self._delete(f"/artifacts/{resource_id}")

    def download_artifact_by_resource_id(
        self,
        resource_id: str,
        maximum_chunk_size: int = 1024,
    ) -> AsyncGenerator[bytes]:
        return self._stream_download_response(
            path=f"/artifacts/download/{resource_id}",
            maximum_chunk_size=maximum_chunk_size,
        )

    async def get_all_payloads(self) -> list[PayloadModel]:
        return await self._request_model("GET", "/payloads/all", _PAYLOAD_LIST)

    async def get_payload_by_resource_id(
        self,
        resource_id: str,
    ) -> PayloadModel:
        return await self._request_model(
            "GET", f"/payloads/{resource_id}", PayloadModel
        )

    async def update_payload_by_resource_id(
        self,
        resource_id: str,
        new_payload_attributes: dict[str, JsonValue],
    ) -> PayloadModel:
        return await self._request_model(
            "PATCH",
            f"/payloads/{resource_id}",
            PayloadModel,
            json=new_payload_attributes,
        )

    async def delete_payload_by_resource_id(self, resource_id: str) -> None:
        await self._delete(f"/payloads/{resource_id}")

    def download_payload_by_resource_id(
        self,
        resource_id: str,
        maximum_chunk_size: int = 1024,
    ) -> AsyncGenerator[bytes]:
        return self._stream_download_response(
            path=f"/payloads/download/{resource_id}",
            maximum_chunk_size=maximum_chunk_size,
        )

    @asynccontextmanager
    async def _request(
        self,
        method: str,
        path: str,
        *,
        authenticated: bool = True,
        **kwargs: Any,
    ) -> AsyncGenerator[aiohttp.ClientResponse]:
        if authenticated and (
            not self.logged_in
            or self._session is None
            or getattr(self._session, "closed", False) is True
        ):
            raise RestAPINotLoggedInError(
                remote_host=self.remote_host,
                remote_port=self.remote_port,
            )

        url = f"{self._api_base_url}{path}"
        started_at = time.perf_counter()
        response: aiohttp.ClientResponse | None = None
        try:
            assert self._session is not None
            async with self._session.request(method, url, **kwargs) as response:
                if response.status >= 400:
                    await self._raise_for_api_error(response=response)
                if not 200 <= response.status < 300:
                    raise RestAPIProtocolError(
                        method=method,
                        url=url,
                        status_code=response.status,
                        message="Unexpected HTTP status.",
                    )
                yield response
        except (
            aiohttp.ClientConnectionError,
            aiohttp.ClientPayloadError,
            TimeoutError,
        ) as exc:
            raise RestAPIConnectionError(method=method, url=url) from exc
        finally:
            self._log_request(
                method=method,
                url=url,
                response=response,
                elapsed_ms=(time.perf_counter() - started_at) * 1000,
            )

    async def _raise_for_api_error(
        self,
        response: aiohttp.ClientResponse,
    ) -> NoReturn:
        if response.status == 401:
            raise RestAPIOperationError(
                status_code=401,
                code="UNAUTHORIZED_ERROR",
                message=(
                    "Failed to perform the requested operation. The current client "
                    "session was unexpectedly logged out. Log in again to continue."
                ),
                detail=None,
            )

        try:
            response_json = await response.json()
        except aiohttp.ContentTypeError, ValueError:
            response_json = None

        # Server errors wrap structured details in an `{"error": ...}` envelope.
        error = response_json.get("error") if isinstance(response_json, dict) else None
        if (
            isinstance(error, dict)
            and isinstance(error.get("code"), str)
            and isinstance(error.get("message"), str)
        ):
            raise RestAPIOperationError(
                status_code=response.status,
                code=error["code"],
                message=error["message"],
                detail=error.get("detail"),
            )

        raise RestAPIOperationError(
            status_code=response.status,
            code="UNEXPECTED_ERROR_RESPONSE",
            message=(
                "Failed to perform the requested operation. The server returned an "
                f"unexpected HTTP {response.status} response."
            ),
            detail={"response_body": response_json},
        )

    @staticmethod
    async def _read_json_body(
        response: aiohttp.ClientResponse,
        method: str,
        url: str,
    ) -> Any:
        if response.status == 204 or response.content_length == 0:
            return None
        try:
            return await response.json()
        except (aiohttp.ContentTypeError, ValueError) as exc:
            raise RestAPIProtocolError(
                method=method,
                url=url,
                status_code=response.status,
                message="Expected a valid JSON response.",
            ) from exc

    async def _make_api_request(
        self,
        method: str,
        path: str,
        **kwargs: Any,
    ) -> Any:
        url = f"{self._api_base_url}{path}"
        async with self._request(method=method, path=path, **kwargs) as response:
            return await self._read_json_body(response, method=method, url=url)

    # Sends a request and validates its JSON response body as `response`.
    async def _request_model[T](
        self,
        method: str,
        path: str,
        response: type[T] | TypeAdapter[T],
        **kwargs: Any,
    ) -> T:
        url = f"{self._api_base_url}{path}"
        adapter = (
            response if isinstance(response, TypeAdapter) else _type_adapter(response)
        )
        async with self._request(method=method, path=path, **kwargs) as http_response:
            payload = await self._read_json_body(http_response, method=method, url=url)
            try:
                return adapter.validate_python(payload)
            except ValidationError as exc:
                raise RestAPIProtocolError(
                    method=method,
                    url=url,
                    status_code=http_response.status,
                    message=(
                        "The response did not match the expected schema "
                        f"({exc.error_count()} validation errors)."
                    ),
                ) from exc

    async def _get(self, path: str, **kwargs: Any) -> Any:
        return await self._make_api_request("GET", path, **kwargs)

    async def _post(self, path: str, **kwargs: Any) -> Any:
        return await self._make_api_request("POST", path, **kwargs)

    async def _patch(self, path: str, **kwargs: Any) -> Any:
        return await self._make_api_request("PATCH", path, **kwargs)

    async def _delete(self, path: str, **kwargs: Any) -> None:
        await self._make_api_request("DELETE", path, **kwargs)

    async def _stream_download_response(
        self,
        path: str,
        maximum_chunk_size: int,
    ) -> AsyncGenerator[bytes]:
        async with self._request(
            method="GET", path=path, timeout=_RESOURCE_TRANSFER_TIMEOUT
        ) as response:
            async for chunk in response.content.iter_chunked(maximum_chunk_size):
                yield chunk

    @staticmethod
    def _build_event_log_params(
        limit: int | None,
        offset: int | None,
    ) -> dict[str, int] | None:
        params: dict[str, int] = {}
        if limit is not None:
            params["limit"] = limit
        if offset is not None:
            params["offset"] = offset
        return params or None

    def _log_request(
        self,
        method: str,
        url: str,
        response: aiohttp.ClientResponse | None,
        elapsed_ms: float,
    ) -> None:
        duration = f"{elapsed_ms:.1f}ms"
        if response is None:
            self._logger.opt(colors=True).debug(
                "<bold><blue>{}</></> {} <bold><red>FAILED</></> {}",
                method.upper(),
                url,
                duration,
            )
            return

        log_format = _HTTP_RESPONSE_LOG_FORMATS.get(
            response.status // 100,
            "<bold><blue>{}</></> {} {} {} {} {}",
        )
        self._logger.opt(colors=True).debug(
            log_format,
            method.upper(),
            url,
            response.status,
            response.reason,
            response.content_length,
            duration,
        )
