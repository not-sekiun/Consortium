import time
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import IO, Any, Literal, NoReturn

import aiohttp
from loguru import logger
from pydantic import JsonValue, SecretStr

from consortium.client.exceptions.rest_api_exceptions import (
    InvalidRestAPICredentialsError,
    InvalidServerRestAPILoginResponseError,
    RestAPIAlreadyLoggedInError,
    RestAPIConnectionError,
    RestAPINotLoggedInError,
    RestAPIOperationError,
    RestAPIProtocolError,
)
from consortium.client.models.logging_models import LoggerType
from consortium.client.utils.lifecycle_utils import complete_cleanup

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


# TODO: Consider auto-generating the client from OpenAPI once the API stabilizes.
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

        self._logger = logger.bind(
            logger_name=str(self), logger_type=LoggerType.CLIENT_REST_API_LOGGER
        )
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

    async def issue_websocket_ticket(self) -> dict[str, JsonValue]:
        return await self._post("/ws/ticket")

    async def get_server_release(self) -> dict[str, JsonValue]:
        return await self._get("/server/release")

    async def get_server_config(self) -> dict[str, JsonValue]:
        return await self._get("/server/config")

    async def get_all_listener_templates(self) -> list[dict[str, JsonValue]]:
        return await self._get("/listener-templates/all")

    async def get_listener_template_by_listener_template_id(
        self,
        listener_template_id: str,
    ) -> dict[str, JsonValue]:
        return await self._get(f"/listener-templates/{listener_template_id}")

    async def create_listener_through_listener_template_by_listener_template_id(
        self,
        listener_template_id: str,
        listener_template_option_values: dict[str, JsonValue],
        name: str | None = None,
        description: str = "",
    ) -> dict[str, JsonValue]:
        # Keep display metadata outside `options` so templates may declare options
        # named `name` or `description` without colliding.
        return await self._post(
            f"/listener-templates/{listener_template_id}",
            json={
                "options": listener_template_option_values,
                "name": name,
                "description": description,
            },
        )

    async def get_all_listeners(self) -> list[dict[str, JsonValue]]:
        return await self._get("/listeners/all")

    async def get_listener_by_listener_id(
        self,
        listener_id: str,
        limit: int | None = None,
        offset: int | None = None,
    ) -> dict[str, JsonValue]:
        return await self._get(
            f"/listeners/{listener_id}",
            params=self._build_event_log_params(limit, offset),
        )

    async def update_listener_by_listener_id(
        self,
        listener_id: str,
        new_listener_attributes: dict[str, JsonValue],
    ) -> dict[str, JsonValue]:
        return await self._patch(
            f"/listeners/{listener_id}",
            json=new_listener_attributes,
        )

    async def delete_listener_by_listener_id(self, listener_id: str) -> None:
        await self._delete(f"/listeners/{listener_id}")

    async def start_listener_by_listener_id(
        self, listener_id: str
    ) -> dict[str, JsonValue]:
        return await self._post(f"/listeners/{listener_id}/start")

    async def stop_listener_by_listener_id(
        self, listener_id: str
    ) -> dict[str, JsonValue]:
        return await self._post(f"/listeners/{listener_id}/stop")

    async def cancel_listener_by_listener_id(
        self, listener_id: str
    ) -> dict[str, JsonValue]:
        return await self._post(f"/listeners/{listener_id}/cancel")

    async def get_all_agent_templates(self) -> list[dict[str, JsonValue]]:
        return await self._get("/agent-templates/all")

    async def get_agent_template_by_agent_template_id(
        self,
        agent_template_id: str,
    ) -> dict[str, JsonValue]:
        return await self._get(f"/agent-templates/{agent_template_id}")

    async def create_agent_generator_through_agent_template_by_agent_template_id(
        self,
        agent_template_id: str,
        agent_template_option_values: dict[str, JsonValue],
        name: str | None = None,
        description: str = "",
    ) -> dict[str, JsonValue]:
        # Keep display metadata outside `options` so templates may declare options
        # named `name` or `description` without colliding.
        return await self._post(
            f"/agent-templates/{agent_template_id}",
            json={
                "options": agent_template_option_values,
                "name": name,
                "description": description,
            },
        )

    async def get_all_agent_generators(self) -> list[dict[str, JsonValue]]:
        return await self._get("/agent-generators/all")

    async def get_agent_generator_by_agent_generator_id(
        self,
        agent_generator_id: str,
        limit: int | None = None,
        offset: int | None = None,
    ) -> dict[str, JsonValue]:
        return await self._get(
            f"/agent-generators/{agent_generator_id}",
            params=self._build_event_log_params(limit, offset),
        )

    async def update_agent_generator_by_agent_generator_id(
        self,
        agent_generator_id: str,
        new_agent_generator_attributes: dict[str, JsonValue],
    ) -> dict[str, JsonValue]:
        return await self._patch(
            f"/agent-generators/{agent_generator_id}",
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

    async def get_all_agents(self) -> list[dict[str, JsonValue]]:
        return await self._get("/agents/all")

    async def get_agent_by_agent_id(self, agent_id: str) -> dict[str, JsonValue]:
        return await self._get(f"/agents/{agent_id}")

    async def update_agent_by_agent_id(
        self,
        agent_id: str,
        new_agent_attributes: dict[str, JsonValue],
    ) -> dict[str, JsonValue]:
        return await self._patch(f"/agents/{agent_id}", json=new_agent_attributes)

    async def delete_agent_by_agent_id(self, agent_id: str) -> None:
        await self._delete(f"/agents/{agent_id}")

    async def task_agent_by_agent_id(
        self,
        agent_id: str,
        command: str,
        arguments: dict[str, JsonValue],
    ) -> dict[str, JsonValue]:
        return await self._post(
            f"/agents/{agent_id}/tasks",
            json={"command": command, "arguments": arguments},
        )

    async def get_all_agent_tasks(
        self,
        agent_id: str | None = None,
        status: Literal["QUEUED", "RUNNING", "SUCCEEDED", "FAILED", "ERRORED"]
        | None = None,
    ) -> list[dict[str, JsonValue]]:
        params: dict[str, str] = {}
        if agent_id is not None:
            params["agent_id"] = agent_id
        if status is not None:
            params["status"] = status
        if params:
            return await self._get("/tasks/all", params=params)
        return await self._get("/tasks/all")

    async def get_agent_task_by_task_id(
        self,
        task_id: str,
        limit: int | None = None,
        offset: int | None = None,
    ) -> dict[str, JsonValue]:
        return await self._get(
            f"/tasks/{task_id}",
            params=self._build_event_log_params(limit, offset),
        )

    async def delete_task_by_task_id(self, task_id: str) -> None:
        await self._delete(f"/tasks/{task_id}")

    async def get_user_info_by_user_id(self, user_id: str) -> dict[str, JsonValue]:
        return await self._get(f"/users/{user_id}")

    async def get_own_user_info(self) -> dict[str, JsonValue]:
        return await self._get("/users/me")

    async def get_all_users_info(self) -> list[dict[str, JsonValue]]:
        return await self._get("/users/all")

    async def update_own_user_display_name(
        self, display_name: str
    ) -> dict[str, JsonValue]:
        return await self._patch(
            "/users/me",
            json={"display_name": display_name},
        )

    async def update_user_display_name_by_user_id(
        self,
        user_id: str,
        display_name: str,
    ) -> dict[str, JsonValue]:
        return await self._patch(
            f"/users/{user_id}",
            json={"display_name": display_name},
        )

    async def get_all_user_accounts(self) -> list[dict[str, JsonValue]]:
        return await self._get("/user-accounts/all")

    async def get_own_user_account(self) -> dict[str, JsonValue]:
        return await self._get("/user-accounts/me")

    async def get_user_account_by_user_account_id(
        self, user_account_id: str
    ) -> dict[str, JsonValue]:
        return await self._get(f"/user-accounts/{user_account_id}")

    async def create_user_account(
        self,
        username: str,
        password: SecretStr,
        role_id: str,
    ) -> dict[str, JsonValue]:
        return await self._post(
            "/user-accounts",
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
    ) -> dict[str, JsonValue]:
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
        return await self._patch("/user-accounts/me", json=payload)

    async def update_user_account_by_user_account_id(
        self,
        user_account_id: str,
        username: str | None = None,
        password: SecretStr | None = None,
        role_id: str | None = None,
    ) -> dict[str, JsonValue]:
        payload: dict[str, JsonValue] = {}
        if username is not None:
            payload["username"] = username
        if password is not None:
            payload["password"] = password.get_secret_value()
        if role_id is not None:
            payload["role_id"] = role_id
        return await self._patch(f"/user-accounts/{user_account_id}", json=payload)

    async def delete_user_account_by_user_account_id(
        self, user_account_id: str
    ) -> None:
        await self._delete(f"/user-accounts/{user_account_id}")

    async def get_all_roles(self) -> list[dict[str, JsonValue]]:
        return await self._get("/roles/all")

    async def create_role(
        self,
        name: str,
        description: str,
        permissions: list[str],
    ) -> dict[str, JsonValue]:
        return await self._post(
            "/roles",
            json={"name": name, "description": description, "permissions": permissions},
        )

    async def get_role_by_role_id(self, role_id: str) -> dict[str, JsonValue]:
        return await self._get(f"/roles/{role_id}")

    async def update_role_by_role_id(
        self,
        role_id: str,
        name: str | None = None,
        description: str | None = None,
        permissions: list[str] | None = None,
    ) -> dict[str, JsonValue]:
        payload: dict[str, JsonValue] = {}
        if name is not None:
            payload["name"] = name
        if description is not None:
            payload["description"] = description
        if permissions is not None:
            payload["permissions"] = list(permissions)
        return await self._patch(f"/roles/{role_id}", json=payload)

    async def delete_role_by_role_id(self, role_id: str) -> None:
        await self._delete(f"/roles/{role_id}")

    async def get_all_assets(self) -> list[dict[str, JsonValue]]:
        return await self._get("/assets/all")

    async def get_asset_by_resource_id(
        self,
        resource_id: str,
    ) -> dict[str, JsonValue]:
        return await self._get(f"/assets/{resource_id}")

    async def update_asset_by_resource_id(
        self,
        resource_id: str,
        new_asset_attributes: dict[str, JsonValue],
    ) -> dict[str, JsonValue]:
        return await self._patch(f"/assets/{resource_id}", json=new_asset_attributes)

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
    ) -> dict[str, JsonValue]:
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

        return await self._post(
            "/assets/upload",
            data=form_data,
            timeout=_RESOURCE_TRANSFER_TIMEOUT,
        )

    async def get_all_artifacts(self) -> list[dict[str, JsonValue]]:
        return await self._get("/artifacts/all")

    async def get_artifact_by_resource_id(
        self,
        resource_id: str,
    ) -> dict[str, JsonValue]:
        return await self._get(f"/artifacts/{resource_id}")

    async def update_artifact_by_resource_id(
        self,
        resource_id: str,
        new_artifact_attributes: dict[str, JsonValue],
    ) -> dict[str, JsonValue]:
        return await self._patch(
            f"/artifacts/{resource_id}",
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

    async def get_all_payloads(self) -> list[dict[str, JsonValue]]:
        return await self._get("/payloads/all")

    async def get_payload_by_resource_id(
        self,
        resource_id: str,
    ) -> dict[str, JsonValue]:
        return await self._get(f"/payloads/{resource_id}")

    async def update_payload_by_resource_id(
        self,
        resource_id: str,
        new_payload_attributes: dict[str, JsonValue],
    ) -> dict[str, JsonValue]:
        return await self._patch(
            f"/payloads/{resource_id}",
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

    async def _make_api_request(
        self,
        method: str,
        path: str,
        **kwargs: Any,
    ) -> Any:
        url = f"{self._api_base_url}{path}"
        async with self._request(method=method, path=path, **kwargs) as response:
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
