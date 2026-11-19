from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import aclosing, asynccontextmanager
from typing import IO, Any, Literal

import aiohttp
from loguru import logger
from pydantic import JsonValue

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

# Repository resource transfers (uploading and downloading assets, artifacts and
# payloads) are not bounded by the total time they take, unlike every other request the
# client makes. aiohttp's default of five minutes for a whole request is a sane bound
# for an API call but an arbitrary one for a transfer, whose duration is set by the size
# of the resource and the speed of the link: it cancels a large upload that is
# progressing perfectly well, and does so with a bare timeout that tells the operator
# nothing about why.
#
# The transfer is bounded by inactivity instead, so a connection that has actually
# stalled still fails rather than hanging forever. `sock_read` only starts counting once
# the request body has been written, meaning it limits how long the server may stay
# silent, not how long a slow upload is allowed to take. It is set generously because
# that silence covers the server storing and checksumming a resource it has only just
# finished receiving.
_RESOURCE_TRANSFER_TIMEOUT = aiohttp.ClientTimeout(
    total=None,
    sock_connect=30,
    sock_read=600,
)


def _requires_authentication(
    async_func: Callable[..., Awaitable[Any]],
) -> Callable[..., Awaitable[Any]]:
    async def wrapper(self, *args, **kwargs) -> Any:
        if not self.logged_in:
            raise RestAPINotLoggedInError(
                remote_host=self.remote_host,
                remote_port=self.remote_port,
            )

        return await async_func(self, *args, **kwargs)

    return wrapper


# TODO: Consider transitioning to auto generation of client code using OpenAPI
#    specifications once the API stabilizes. Figure out how to not have the API be name
#    mangled.
class RestAPI:
    def __init__(
        self,
        username: str,
        password: str,
        remote_host: str,
        remote_port: int,
    ):
        self.username = username
        self.password = password
        self.remote_host = remote_host
        self.remote_port = remote_port

        self.logged_in = False
        self.json_web_token = None

        self._logger = logger.bind(
            logger_name=str(self), logger_type=LoggerType.CLIENT_REST_API_LOGGER
        )
        self._api_base_url = f"http://{self.remote_host}:{self.remote_port}/api"
        self._aiohttp_client_session = aiohttp.ClientSession()

    def __str__(self):
        return f"Client RestAPI ({self.remote_host}:{self.remote_port})"

    def __repr__(self):
        return (
            f"RestAPI("
            f"username={repr(self.username)}, "
            f"password={repr(self.password)},"
            f"remote_host={repr(self.remote_host)}, "
            f"remote_port={repr(self.remote_port)}"
            f")"
        )

    async def connect(self) -> None:
        if self.logged_in:
            raise RestAPIAlreadyLoggedInError(
                remote_host=self.remote_host,
                remote_port=self.remote_port,
                username=self.username,
            )

        if self._aiohttp_client_session.closed is True:
            self._aiohttp_client_session = aiohttp.ClientSession()
        url = f"{self._api_base_url}/login"
        try:
            async with self._request(
                "POST",
                url,
                data={
                    "username": self.username,
                    "password": self.password,
                },
                timeout=aiohttp.ClientTimeout(total=10),
            ) as response:
                if response.status == 401:
                    raise InvalidRestAPICredentialsError(
                        remote_host=self.remote_host,
                        remote_port=self.remote_port,
                        username=self.username,
                    )
                response_json = await self._read_response_json(response, "POST", url)
                self._check_for_api_error_response(response.status, response_json)
                if (
                    response.status != 200
                    or response_json.get("token_type") != "bearer"
                    or not isinstance(response_json.get("access_token"), str)
                    or not response_json["access_token"]
                ):
                    raise RestAPIProtocolError(
                        "POST", url, response.status, "Invalid login response."
                    )
        except BaseException as exc:
            try:
                await self.close()
            except Exception as cleanup_error:
                exc.add_note(f"Local REST cleanup also failed: {cleanup_error}")
            if isinstance(exc, RestAPIProtocolError):
                raise InvalidServerRestAPILoginResponseError(
                    remote_host=self.remote_host,
                    remote_port=self.remote_port,
                    username=self.username,
                    status_code=exc.status_code,
                ) from exc
            raise

        self.json_web_token = response_json["access_token"]
        self._aiohttp_client_session.headers.update(
            {"Authorization": f"Bearer {response_json['access_token']}"},
        )
        self.logged_in = True

    async def close(self) -> None:
        self.logged_in = False
        self.json_web_token = None
        self._aiohttp_client_session.headers.pop("Authorization", None)
        await complete_cleanup(self._aiohttp_client_session.close())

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

    # Wrapper methods for the /api/login API endpoints.
    async def login(self, username: str, password: str) -> dict[str, JsonValue]:
        return await self._make_api_request(
            method="POST",
            url=f"{self._api_base_url}/login",
            data={
                "username": username,
                "password": password,
            },
        )

    # Wrapper methods for the /api/logout API endpoint.
    @_requires_authentication
    async def logout(self) -> None:
        return await self._make_api_request(
            method="POST",
            url=f"{self._api_base_url}/logout",
            allow_empty_response=True,
        )

    # Wrapper methods for the /api/ws/ticket API endpoint.
    @_requires_authentication
    async def issue_websocket_ticket(self) -> dict[str, JsonValue]:
        return await self._make_api_request(
            method="POST",
            url=f"{self._api_base_url}/ws/ticket",
        )

    # Wrapper methods for the /api/server API endpoints.
    @_requires_authentication
    async def get_server_release(self) -> dict[str, JsonValue]:
        return await self._make_api_request(
            method="GET",
            url=f"{self._api_base_url}/server/release",
        )

    @_requires_authentication
    async def get_server_config(self) -> dict[str, JsonValue]:
        return await self._make_api_request(
            method="GET",
            url=f"{self._api_base_url}/server/config",
        )

    # Wrapper methods for the /api/listener-templates API endpoint.
    @_requires_authentication
    async def get_all_listener_templates(self) -> list[dict[str, JsonValue]]:
        return await self._make_api_request(
            response_type=list,
            method="GET",
            url=f"{self._api_base_url}/listener-templates/all",
        )

    @_requires_authentication
    async def get_listener_template_by_listener_template_id(
        self,
        listener_template_id: str,
    ) -> dict[str, JsonValue]:
        return await self._make_api_request(
            method="GET",
            url=f"{self._api_base_url}/listener-templates/{listener_template_id}",
        )

    @_requires_authentication
    async def create_listener_through_listener_template_by_listener_template_id(
        self,
        listener_template_id: str,
        listener_template_option_values: dict[str, JsonValue],
        name: str | None = None,
        description: str = "",
    ) -> dict[str, JsonValue]:
        # The created listener's `name` and `description` are display metadata and are
        # sent as fields of their own, separate from the creating listener template's
        # option values. A listener template is free to declare its own option called
        # `name` or `description`: those stay inside `options` and are never conflated
        # with the fields here. A `name` of `None` leaves the server to generate one.
        return await self._make_api_request(
            method="POST",
            url=f"{self._api_base_url}/listener-templates/{listener_template_id}",
            json={
                "options": listener_template_option_values,
                "name": name,
                "description": description,
            },
        )

    # Wrapper methods for the /api/listeners API endpoint.
    @_requires_authentication
    async def get_all_listeners(self) -> list[dict[str, JsonValue]]:
        # Collection responses omit per-resource event log entries, so this endpoint
        # takes no limit/offset. Use get_listener_by_listener_id to page a specific
        # listener's event log.
        return await self._make_api_request(
            response_type=list,
            method="GET",
            url=f"{self._api_base_url}/listeners/all",
        )

    @_requires_authentication
    async def get_listener_by_listener_id(
        self,
        listener_id: str,
        limit: int | None = None,
        offset: int | None = None,
    ) -> dict[str, JsonValue]:
        params = self._build_event_log_params(limit, offset)
        return await self._make_api_request(
            method="GET",
            url=f"{self._api_base_url}/listeners/{listener_id}",
            params=params if params else None,
        )

    @_requires_authentication
    async def update_listener_by_listener_id(
        self,
        listener_id: str,
        new_listener_attributes: dict[str, JsonValue],
    ) -> dict[str, JsonValue]:
        return await self._make_api_request(
            method="PATCH",
            url=f"{self._api_base_url}/listeners/{listener_id}",
            json=new_listener_attributes,
        )

    @_requires_authentication
    async def delete_listener_by_listener_id(
        self,
        listener_id: str,
    ):
        return await self._make_api_request(
            method="DELETE",
            allow_empty_response=True,
            url=f"{self._api_base_url}/listeners/{listener_id}",
        )

    @_requires_authentication
    async def start_listener_by_listener_id(
        self, listener_id: str
    ) -> dict[str, JsonValue]:
        return await self._make_api_request(
            method="POST",
            url=f"{self._api_base_url}/listeners/{listener_id}/start",
        )

    @_requires_authentication
    async def stop_listener_by_listener_id(
        self, listener_id: str
    ) -> dict[str, JsonValue]:
        return await self._make_api_request(
            method="POST",
            url=f"{self._api_base_url}/listeners/{listener_id}/stop",
        )

    @_requires_authentication
    async def cancel_listener_by_listener_id(
        self, listener_id: str
    ) -> dict[str, JsonValue]:
        return await self._make_api_request(
            method="POST",
            url=f"{self._api_base_url}/listeners/{listener_id}/cancel",
        )

    # Wrapper methods for the /api/agent-templates API endpoint.
    @_requires_authentication
    async def get_all_agent_templates(self) -> list[dict[str, JsonValue]]:
        return await self._make_api_request(
            response_type=list,
            method="GET",
            url=f"{self._api_base_url}/agent-templates/all",
        )

    @_requires_authentication
    async def get_agent_template_by_agent_template_id(
        self,
        agent_template_id: str,
    ) -> dict[str, JsonValue]:
        return await self._make_api_request(
            method="GET",
            url=f"{self._api_base_url}/agent-templates/{agent_template_id}",
        )

    @_requires_authentication
    async def create_agent_generator_through_agent_template_by_agent_template_id(
        self,
        agent_template_id: str,
        agent_template_option_values: dict[str, JsonValue],
        name: str | None = None,
        description: str = "",
    ) -> dict[str, JsonValue]:
        # The created agent generator's `name` and `description` are display metadata and
        # are sent as fields of their own, separate from the creating agent template's
        # option values. An agent template is free to declare its own option called
        # `name` or `description`: those stay inside `options` and are never conflated
        # with the fields here. A `name` of `None` leaves the server to generate one.
        return await self._make_api_request(
            method="POST",
            url=f"{self._api_base_url}/agent-templates/{agent_template_id}",
            json={
                "options": agent_template_option_values,
                "name": name,
                "description": description,
            },
        )

    # Wrapper methods for the /api/agent-generators API endpoint.
    @_requires_authentication
    async def get_all_agent_generators(self) -> list[dict[str, JsonValue]]:
        # Collection responses omit per-resource event log entries, so this endpoint
        # takes no limit/offset. Use get_agent_generator_by_agent_generator_id to page a
        # specific generator's event log.
        return await self._make_api_request(
            response_type=list,
            method="GET",
            url=f"{self._api_base_url}/agent-generators/all",
        )

    @_requires_authentication
    async def get_agent_generator_by_agent_generator_id(
        self,
        agent_generator_id: str,
        limit: int | None = None,
        offset: int | None = None,
    ) -> dict[str, JsonValue]:
        params = self._build_event_log_params(limit, offset)
        return await self._make_api_request(
            method="GET",
            url=f"{self._api_base_url}/agent-generators/{agent_generator_id}",
            params=params if params else None,
        )

    @_requires_authentication
    async def update_agent_generator_by_agent_generator_id(
        self,
        agent_generator_id: str,
        new_agent_generator_attributes: dict[str, JsonValue],
    ) -> dict[str, JsonValue]:
        return await self._make_api_request(
            method="PATCH",
            url=f"{self._api_base_url}/agent-generators/{agent_generator_id}",
            json=new_agent_generator_attributes,
        )

    @_requires_authentication
    async def delete_agent_generator_by_agent_generator_id(
        self,
        agent_generator_id: str,
    ) -> None:
        return await self._make_api_request(
            method="DELETE",
            allow_empty_response=True,
            url=f"{self._api_base_url}/agent-generators/{agent_generator_id}",
        )

    @_requires_authentication
    async def start_agent_generator_by_agent_generator_id(
        self,
        agent_generator_id: str,
    ) -> dict[str, JsonValue]:
        return await self._make_api_request(
            method="POST",
            url=f"{self._api_base_url}/agent-generators/{agent_generator_id}/start",
        )

    @_requires_authentication
    async def stop_agent_generator_by_agent_generator_id(
        self,
        agent_generator_id: str,
    ) -> dict[str, JsonValue]:
        return await self._make_api_request(
            method="POST",
            url=f"{self._api_base_url}/agent-generators/{agent_generator_id}/stop",
        )

    @_requires_authentication
    async def cancel_agent_generator_by_agent_generator_id(
        self,
        agent_generator_id: str,
    ) -> dict[str, JsonValue]:
        return await self._make_api_request(
            method="POST",
            url=f"{self._api_base_url}/agent-generators/{agent_generator_id}/cancel",
        )

    # Wrapper methods for the /api/agents and /api/tasks API endpoints.
    @_requires_authentication
    async def get_all_agents(self) -> list[dict[str, JsonValue]]:
        return await self._make_api_request(
            response_type=list,
            method="GET",
            url=f"{self._api_base_url}/agents/all",
        )

    @_requires_authentication
    async def get_agent_by_agent_id(self, agent_id: str) -> dict[str, JsonValue]:
        return await self._make_api_request(
            method="GET",
            url=f"{self._api_base_url}/agents/{agent_id}",
        )

    @_requires_authentication
    async def get_all_agent_tasks(self) -> list[dict[str, JsonValue]]:
        # Collection responses omit per-task event log entries, so this endpoint takes no
        # limit/offset. Use get_agent_task_by_task_id to page a specific task's events.
        return await self._make_api_request(
            response_type=list,
            method="GET",
            url=f"{self._api_base_url}/tasks/all",
        )

    @_requires_authentication
    async def get_agent_task_by_task_id(
        self,
        task_id: str,
        limit: int | None = None,
        offset: int | None = None,
    ):
        params = self._build_event_log_params(limit, offset)
        return await self._make_api_request(
            method="GET",
            url=f"{self._api_base_url}/tasks/{task_id}",
            params=params if params else None,
        )

    @_requires_authentication
    async def get_all_agent_tasks_by_agent_id(
        self,
        agent_id: str,
    ) -> list[dict[str, JsonValue]]:
        # Collection responses omit per-task event log entries, so this endpoint takes no
        # limit/offset. Use get_agent_task_by_task_id to page a specific task's events.
        return await self._make_api_request(
            response_type=list,
            method="GET",
            url=f"{self._api_base_url}/tasks/all",
            params={"agent_id": agent_id},
        )

    @_requires_authentication
    async def get_all_queued_tasks_by_agent_id(
        self,
        agent_id: str,
    ) -> list[dict[str, JsonValue]]:
        return await self._make_api_request(
            response_type=list,
            method="GET",
            url=f"{self._api_base_url}/tasks/all",
            params={"agent_id": agent_id, "status": "QUEUED"},
        )

    @_requires_authentication
    async def get_all_running_agent_tasks_by_agent_id(
        self,
        agent_id: str,
    ) -> list[dict[str, JsonValue]]:
        return await self._make_api_request(
            response_type=list,
            method="GET",
            url=f"{self._api_base_url}/tasks/all",
            params={"agent_id": agent_id, "status": "RUNNING"},
        )

    @_requires_authentication
    async def get_all_completed_tasks_by_agent_id(
        self,
        agent_id: str,
    ) -> list[dict[str, JsonValue]]:
        tasks = await self._make_api_request(
            response_type=list,
            method="GET",
            url=f"{self._api_base_url}/tasks/all",
            params={"agent_id": agent_id},
        )
        return [
            task
            for task in tasks
            if task["status"]["state"] in {"SUCCEEDED", "FAILED", "ERRORED"}
        ]

    @_requires_authentication
    async def delete_task_by_task_id(
        self,
        task_id: str,
    ) -> None:
        return await self._make_api_request(
            method="DELETE",
            allow_empty_response=True,
            url=f"{self._api_base_url}/tasks/{task_id}",
        )

    @_requires_authentication
    async def update_agent_by_agent_id(
        self,
        agent_id: str,
        new_agent_attributes: dict[str, JsonValue],
    ) -> dict[str, JsonValue]:
        return await self._make_api_request(
            method="PATCH",
            url=f"{self._api_base_url}/agents/{agent_id}",
            json=new_agent_attributes,
        )

    @_requires_authentication
    async def delete_agent_by_agent_id(
        self,
        agent_id: str,
    ) -> None:
        return await self._make_api_request(
            method="DELETE",
            allow_empty_response=True,
            url=f"{self._api_base_url}/agents/{agent_id}",
        )

    # Wrapper methods for the /api/users API endpoint.
    @_requires_authentication
    async def get_user_info_by_user_id(
        self,
        user_id: str,
    ) -> dict[str, JsonValue]:
        return await self._make_api_request(
            method="GET",
            url=f"{self._api_base_url}/users/{user_id}",
        )

    @_requires_authentication
    async def get_own_user_info(self) -> dict[str, JsonValue]:
        return await self._make_api_request(
            method="GET",
            url=f"{self._api_base_url}/users/me",
        )

    @_requires_authentication
    async def get_all_users_info(self) -> list[dict[str, JsonValue]]:
        return await self._make_api_request(
            response_type=list,
            method="GET",
            url=f"{self._api_base_url}/users/all",
        )

    @_requires_authentication
    async def task_agent_by_agent_id(
        self,
        agent_id: str,
        command: str,
        arguments: dict[str, JsonValue],
    ) -> dict[str, JsonValue]:
        return await self._make_api_request(
            method="POST",
            url=f"{self._api_base_url}/agents/{agent_id}/tasks",
            json={"command": command, "arguments": arguments},
        )

    # Wrapper methods for the /api/assets API endpoint.
    async def get_all_assets(
        self,
    ) -> list[dict[str, JsonValue]]:
        return await self._make_api_request(
            response_type=list,
            method="GET",
            url=f"{self._api_base_url}/assets/all",
        )

    @_requires_authentication
    async def update_asset_by_resource_id(
        self,
        resource_id: str,
        new_asset_attributes: dict[str, JsonValue],
    ) -> dict[str, JsonValue]:
        return await self._make_api_request(
            method="PATCH",
            url=f"{self._api_base_url}/assets/{resource_id}",
            json=new_asset_attributes,
        )

    @_requires_authentication
    async def delete_asset_by_resource_id(
        self,
        resource_id: str,
    ) -> None:
        return await self._make_api_request(
            method="DELETE",
            allow_empty_response=True,
            url=f"{self._api_base_url}/assets/{resource_id}",
        )

    # Wrapper methods for the /api/assets API endpoint.
    async def get_asset_by_resource_id(
        self,
        resource_id: str,
    ) -> dict[str, JsonValue]:
        return await self._make_api_request(
            method="GET",
            url=f"{self._api_base_url}/assets/{resource_id}",
        )

    async def download_asset_by_resource_id(
        self,
        resource_id: str,
        maximum_chunk_size: int = 1024,
    ) -> AsyncGenerator[bytes]:
        # Use aclosing() when ending iteration before EOF.
        async with aclosing(
            self._stream_download_response(
                url=f"{self._api_base_url}/assets/download/{resource_id}",
                maximum_chunk_size=maximum_chunk_size,
            )
        ) as stream:
            async for chunk in stream:
                yield chunk

    @_requires_authentication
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
        form_data = {
            "file": file_object,
            "is_directory": str(is_directory).lower(),
            "name": name,
            "description": description,
        }
        # The server validates `directory_archive_file_format` against a `Literal` of
        # archive extensions, so the field is omitted entirely rather than sent as an
        # empty string when no format applies (every file upload, and any directory
        # upload whose format is inferred from the filename instead). An empty string
        # is not a member of that `Literal` and fails validation with a 422 before the
        # endpoint is ever reached.
        if asset_directory_archive_file_format is not None:
            form_data["directory_archive_file_format"] = (
                asset_directory_archive_file_format
            )

        return await self._make_api_request(
            method="POST",
            url=f"{self._api_base_url}/assets/upload",
            data=form_data,
            timeout=_RESOURCE_TRANSFER_TIMEOUT,
        )

    # Wrapper methods for the /api/artifacts API endpoint.
    @_requires_authentication
    async def get_all_artifacts(
        self,
    ) -> list[dict[str, JsonValue]]:
        return await self._make_api_request(
            response_type=list,
            method="GET",
            url=f"{self._api_base_url}/artifacts/all",
        )

    @_requires_authentication
    async def get_artifact_by_resource_id(
        self,
        resource_id: str,
    ) -> dict[str, JsonValue]:
        return await self._make_api_request(
            method="GET",
            url=f"{self._api_base_url}/artifacts/{resource_id}",
        )

    @_requires_authentication
    async def update_artifact_by_resource_id(
        self,
        resource_id: str,
        new_artifact_attributes: dict[str, JsonValue],
    ) -> dict[str, JsonValue]:
        return await self._make_api_request(
            method="PATCH",
            url=f"{self._api_base_url}/artifacts/{resource_id}",
            json=new_artifact_attributes,
        )

    @_requires_authentication
    async def delete_artifact_by_resource_id(
        self,
        resource_id: str,
    ) -> None:
        return await self._make_api_request(
            method="DELETE",
            allow_empty_response=True,
            url=f"{self._api_base_url}/artifacts/{resource_id}",
        )

    async def download_artifact_by_resource_id(
        self,
        resource_id: str,
        maximum_chunk_size: int = 1024,
    ) -> AsyncGenerator[bytes]:
        # Use aclosing() when ending iteration before EOF.
        async with aclosing(
            self._stream_download_response(
                url=f"{self._api_base_url}/artifacts/download/{resource_id}",
                maximum_chunk_size=maximum_chunk_size,
            )
        ) as stream:
            async for chunk in stream:
                yield chunk

    # Wrapper methods for the /api/payloads API endpoint.
    @_requires_authentication
    async def get_all_payloads(self) -> list[dict[str, JsonValue]]:
        return await self._make_api_request(
            response_type=list,
            method="GET",
            url=f"{self._api_base_url}/payloads/all",
        )

    @_requires_authentication
    async def get_payload_by_resource_id(
        self,
        resource_id: str,
    ) -> dict[str, JsonValue]:
        return await self._make_api_request(
            method="GET",
            url=f"{self._api_base_url}/payloads/{resource_id}",
        )

    @_requires_authentication
    async def update_payload_by_resource_id(
        self,
        resource_id: str,
        new_payload_attributes: dict[str, JsonValue],
    ) -> dict[str, JsonValue]:
        return await self._make_api_request(
            method="PATCH",
            url=f"{self._api_base_url}/payloads/{resource_id}",
            json=new_payload_attributes,
        )

    @_requires_authentication
    async def delete_payload_by_resource_id(
        self,
        resource_id: str,
    ) -> None:
        return await self._make_api_request(
            method="DELETE",
            allow_empty_response=True,
            url=f"{self._api_base_url}/payloads/{resource_id}",
        )

    async def download_payload_by_resource_id(
        self,
        resource_id: str,
        maximum_chunk_size: int = 1024,
    ) -> AsyncGenerator[bytes]:
        # Use aclosing() when ending iteration before EOF.
        async with aclosing(
            self._stream_download_response(
                url=f"{self._api_base_url}/payloads/download/{resource_id}",
                maximum_chunk_size=maximum_chunk_size,
            )
        ) as stream:
            async for chunk in stream:
                yield chunk

    async def _stream_download_response(
        self,
        url: str,
        maximum_chunk_size: int,
    ) -> AsyncGenerator[bytes]:
        async with self._request(
            "GET", url, timeout=_RESOURCE_TRANSFER_TIMEOUT
        ) as response:
            if response.status >= 400:
                response_json = await self._read_response_json(response, "GET", url)
                self._check_for_api_error_response(response.status, response_json)
            if not 200 <= response.status < 300:
                raise RestAPIProtocolError(
                    "GET",
                    url,
                    response.status,
                    "Expected a successful download response.",
                )
            async for chunk in response.content.iter_chunked(maximum_chunk_size):
                yield chunk

    @asynccontextmanager
    async def _request(self, method: str, url: str, *args, **kwargs):
        response = None
        try:
            async with self._aiohttp_client_session.request(
                method, url, *args, **kwargs
            ) as response:
                yield response
        except (aiohttp.ClientError, TimeoutError) as exc:
            raise RestAPIConnectionError(
                method=method,
                url=url,
                status_code=response.status if response is not None else None,
            ) from exc

    @staticmethod
    def _build_event_log_params(
        limit: int | None,
        offset: int | None,
    ) -> dict[str, JsonValue]:
        params = {}
        if limit is not None:
            params["limit"] = limit
        if offset is not None:
            params["offset"] = offset
        return params

    @staticmethod
    async def _read_response_json(
        response: aiohttp.ClientResponse,
        method: str,
        url: str,
        response_type: type[dict] | type[list] = dict,
        allow_empty_response: bool = False,
    ) -> Any:
        if response.status == 401:
            RestAPI._check_for_api_error_response(response.status, None)
        if response.status == 204 and allow_empty_response:
            return None
        try:
            response_json = await response.json()
        except (aiohttp.ContentTypeError, ValueError) as exc:
            # Preserve HTTP failures even when an intermediary sends a non-JSON body.
            if response.status >= 400:
                RestAPI._check_for_api_error_response(response.status, None)
            raise RestAPIProtocolError(
                method, url, response.status, "Expected a valid JSON response."
            ) from exc
        if response.status < 400 and (
            not 200 <= response.status < 300
            or not isinstance(response_json, response_type)
            or (
                response_type is list
                and any(not isinstance(item, dict) for item in response_json)
            )
        ):
            raise RestAPIProtocolError(
                method,
                url,
                response.status,
                f"Expected a JSON {response_type.__name__} response.",
            )
        return response_json

    @staticmethod
    def _check_for_api_error_response(
        status_code: int, response_json: JsonValue | None
    ) -> None:
        if status_code < 400:
            return

        if status_code == 401:
            raise RestAPIOperationError(
                status_code=status_code,
                code="UNAUTHORIZED_ERROR",
                message=(
                    "Failed to perform the requested operation. The current client "
                    "session was unexpectedly logged out. Log in again to continue."
                ),
                detail=None,
            )

        # The server wraps every error it raises in an `{"error": ...}` envelope, and
        # that envelope is what carries the useful error information back to the
        # operator.
        error = response_json.get("error") if isinstance(response_json, dict) else None

        if (
            isinstance(error, dict)
            and isinstance(error.get("code"), str)
            and isinstance(error.get("message"), str)
        ):
            raise RestAPIOperationError(
                status_code=status_code,
                code=error["code"],
                message=error["message"],
                detail=error.get("detail"),
            )

        raise RestAPIOperationError(
            status_code=status_code,
            code="UNEXPECTED_ERROR_RESPONSE",
            message=(
                "Failed to perform the requested operation. The server returned an "
                f"unexpected HTTP {status_code} response."
            ),
            detail={"response_body": response_json},
        )

    def _log_request_and_response(
        self,
        method: str,
        url: str,
        response: aiohttp.ClientResponse,
        response_json: JsonValue,
    ):
        _http_response_code_to_color_string_map = {
            1: "<bold><cyan>",
            2: "<bold><green>",
            3: "<bold><cyan>",
            4: "<bold><yellow>",
            5: "<bold><red>",
        }
        color_string = _http_response_code_to_color_string_map[response.status // 100]
        format_string = (
            "<bold><blue>{}</></> {} " + color_string + "{} {}" + "</></> " + "{} {}"
        )
        self._logger.opt(colors=True).debug(
            format_string,
            method.upper(),
            url,
            response.status,
            response.reason,
            response.content_length,
            response_json,
        )

    async def _make_api_request(
        self,
        method: str,
        url: str,
        *args,
        response_type: type[dict] | type[list] = dict,
        allow_empty_response: bool = False,
        **kwargs,
    ) -> Any:
        async with self._request(method, url, *args, **kwargs) as response:
            response_json = await self._read_response_json(
                response, method, url, response_type, allow_empty_response
            )
            self._log_request_and_response(
                method=method,
                url=url,
                response=response,
                response_json=response_json,
            )
            self._check_for_api_error_response(
                status_code=response.status, response_json=response_json
            )
            return response_json
