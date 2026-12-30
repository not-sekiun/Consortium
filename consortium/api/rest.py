"""Typed client for the Consortium server's REST API (`/api`).

Methods that return models validate the response against `consortium.api.models`
and raise `RestAPIProtocolError` on a mismatch. Downloads return async generators
of bytes. Methods with no result return `None`.
"""

import functools
import ssl
import time
import urllib.parse
from collections.abc import AsyncGenerator, Collection, Sequence
from contextlib import asynccontextmanager
from types import TracebackType
from typing import IO, Any, Literal, NoReturn, Self
from uuid import UUID

import aiohttp
from loguru import logger
from pydantic import JsonValue, SecretStr, TypeAdapter, ValidationError

from consortium.api._lifecycle import complete_cleanup
from consortium.api.exceptions import (
    InvalidRestAPICredentialsError,
    InvalidRestAPIPathParameterError,
    InvalidServerRestAPILoginResponseError,
    RestAPIAlreadyLoggedInError,
    RestAPIConnectionError,
    RestAPINotLoggedInError,
    RestAPIOperationError,
    RestAPIProtocolError,
    RestAPITLSError,
)
from consortium.api.models.agent_generator_models import (
    AgentGeneratorModel,
    AgentGeneratorSort,
)
from consortium.api.models.agent_models import AgentModel, AgentSort
from consortium.api.models.agent_template_models import (
    AgentTemplateModel,
    AgentTemplateSort,
)
from consortium.api.models.channel_models import ChannelModel
from consortium.api.models.credential_models import (
    CredentialBulkIngestResultModel,
    CredentialIngestResultModel,
    CredentialModel,
    CredentialSecretModel,
    CredentialSightingModel,
    CredentialSort,
)
from consortium.api.models.enums import (
    CredentialStatus,
    CredentialType,
    StageSourceType,
)
from consortium.api.models.listener_models import ListenerModel, ListenerSort
from consortium.api.models.listener_template_models import (
    ListenerTemplateModel,
    ListenerTemplateSort,
)
from consortium.api.models.remote_provider_models import (
    RemoteProviderModel,
    RemoteProviderSummaryModel,
)
from consortium.api.models.repository_models import (
    ArtifactModel,
    ArtifactSort,
    AssetModel,
    AssetSort,
    PayloadModel,
    PayloadSort,
)
from consortium.api.models.role_models import RoleModel, RoleSort
from consortium.api.models.server_models import ReleaseModel, ServerConfigResponseModel
from consortium.api.models.stage_models import StageModel, StageSort
from consortium.api.models.task_models import TaskModel, TaskSort
from consortium.api.models.user_account_models import (
    UserAccountModel,
    UserAccountSort,
)
from consortium.api.models.user_models import UserModel, UserSort
from consortium.api.models.websocket_ticket_models import WebsocketTicketModel

# The `logger_type` this transport's log records are bound with.
_LOGGER_TYPE = "CLIENT_REST_API_LOGGER"

_LISTENER_TEMPLATE_LIST = TypeAdapter(list[ListenerTemplateModel])
_LISTENER_LIST = TypeAdapter(list[ListenerModel])
_AGENT_TEMPLATE_LIST = TypeAdapter(list[AgentTemplateModel])
_AGENT_GENERATOR_LIST = TypeAdapter(list[AgentGeneratorModel])
_REMOTE_PROVIDER_LIST = TypeAdapter(list[RemoteProviderSummaryModel])
_AGENT_LIST = TypeAdapter(list[AgentModel])
_TASK_LIST = TypeAdapter(list[TaskModel])
_CREDENTIAL_LIST = TypeAdapter(list[CredentialModel])
_CREDENTIAL_SIGHTING_LIST = TypeAdapter(list[CredentialSightingModel])
_CHANNEL_LIST = TypeAdapter(list[ChannelModel])
_USER_LIST = TypeAdapter(list[UserModel])
_USER_ACCOUNT_LIST = TypeAdapter(list[UserAccountModel])
_ROLE_LIST = TypeAdapter(list[RoleModel])
_ASSET_LIST = TypeAdapter(list[AssetModel])
_ARTIFACT_LIST = TypeAdapter(list[ArtifactModel])
_PAYLOAD_LIST = TypeAdapter(list[PayloadModel])
_STAGE_LIST = TypeAdapter(list[StageModel])

_UNSET = sentinel("_UNSET")


@functools.cache
def _type_adapter[T](response_type: type[T]) -> TypeAdapter[T]:
    return TypeAdapter(response_type)


def _path_segment(value: str | UUID, name: str) -> str:
    segment = str(value)
    if (
        not segment
        or segment in (".", "..")
        or any(character in segment for character in ("/", "\\", "?", "#", "%"))
    ):
        raise InvalidRestAPIPathParameterError(name=name)
    return urllib.parse.quote(segment, safe="")


# A request body or query without the fields that were not given.
def _without_none(**fields: Any) -> dict[str, Any]:
    return {name: value for name, value in fields.items() if value is not None}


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
    """Client for the Consortium server's REST API.

    Use `async with` to log in on entry and log out on exit, or call `connect()`
    and `disconnect()` explicitly. Pass resource IDs as UUID strings.

    A user is a live session with its own `user_id` and display name. A user
    account is the stored identity that can have several sessions. A session
    can also exist without an account.

    Args:
        username: Username of the user account to log in as.
        password: Password of that user account.
        remote_host: Host name or address of the server.
        remote_port: Port the server listens on.
        use_tls: Whether to connect over HTTPS. Must match the server: nothing is
            detected, and there is no fallback to HTTP.
        tls_ca_file: Path to a PEM file of the certificates to trust in place of
            the system's, for a server with a self-signed or private certificate.
            Requires `use_tls`.

    Attributes:
        logged_in: Whether the client has a local session. This stays `True`
            if the server expires or revokes the session. Call `disconnect()`
            before logging in again.
        json_web_token: Bearer token for the local session, or `None` before
            login and after `disconnect()`.

    Raises:
        RestAPINotLoggedInError: The client is not logged in.
        InvalidRestAPIPathParameterError: A path parameter (such as a resource
            ID) is empty, `.`/`..`, or contains path-traversal or delimiter
            characters (`/`, `\\`, `?`, `#`, `%`).
        RestAPIConnectionError: The transport failed or timed out. The subclass
            `RestAPITLSError` covers TLS configuration and certificate errors.
        RestAPIProtocolError: The response was not valid for the call.
        RestAPIOperationError: The server answered with an error. It carries
            `status_code`, `code` (a stable error string), `message` and
            `detail`. Status 403 with code `FORBIDDEN_ERROR` means the role
            lacks the permission the call requires. Status 401 with code
            `UNAUTHORIZED_ERROR` means the server no longer accepts the session.
            Request validation failures return 422, including malformed IDs.
    """

    def __init__(
        self,
        username: str,
        password: str,
        remote_host: str,
        remote_port: int,
        use_tls: bool = False,
        tls_ca_file: str | None = None,
    ):
        self.username = username
        self.password = SecretStr(password)
        self.remote_host = remote_host
        self.remote_port = remote_port
        self.use_tls = use_tls
        self.tls_ca_file = tls_ca_file

        self.logged_in = False
        self.json_web_token: str | None = None

        self._logger = logger.bind(logger_name=str(self), logger_type=_LOGGER_TYPE)
        scheme = "https" if self.use_tls else "http"
        self._api_base_url = f"{scheme}://{self.remote_host}:{self.remote_port}/api"
        self._session: aiohttp.ClientSession | None = None

    def __str__(self) -> str:
        return f"Client RestAPI ({self.remote_host}:{self.remote_port})"

    def __repr__(self) -> str:
        return (
            f"RestAPI("
            f"username={self.username!r}, "
            f"password={self.password!r}, "
            f"remote_host={self.remote_host!r}, "
            f"remote_port={self.remote_port!r}, "
            f"use_tls={self.use_tls!r}, "
            f"tls_ca_file={self.tls_ca_file!r}"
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
        """Log in to the server and open the session used by every other call.

        Raises:
            RestAPIAlreadyLoggedInError: If the client is already logged in.
            InvalidRestAPICredentialsError: If login returns HTTP 401, including
                when the server rate limits login attempts.
            RestAPIOperationError: If login returns another HTTP error status.
            InvalidServerRestAPILoginResponseError: If a successful response
                lacks a valid bearer token or has a status other than 200.
            RestAPIConnectionError: If the server cannot be reached or times out
                (10 seconds).
            RestAPITLSError: If the server's certificate is not trusted,
                `tls_ca_file` cannot be loaded, or it is set without `use_tls`.
        """
        if self.logged_in:
            raise RestAPIAlreadyLoggedInError(
                remote_host=self.remote_host,
                remote_port=self.remote_port,
                username=self.username,
            )

        if self._session is None or getattr(self._session, "closed", False) is True:
            self._session = aiohttp.ClientSession(connector=self._create_connector())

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
                        url=f"{self._api_base_url}/login",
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
                        url=f"{self._api_base_url}/login",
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
                await self._discard_session()
            except Exception as cleanup_error:
                login_error.add_note(f"Local REST cleanup also failed: {cleanup_error}")
            if login_error is not exc:
                raise login_error from None
            raise

        self.json_web_token = response_json["access_token"]
        self._session.headers.update({"Authorization": f"Bearer {self.json_web_token}"})
        self.logged_in = True

    def _create_connector(self) -> aiohttp.TCPConnector | None:
        login_url = f"{self._api_base_url}/login"
        if not self.use_tls:
            # Refused rather than ignored: the password would be sent unencrypted by a
            # caller who expects TLS.
            if self.tls_ca_file is not None:
                raise RestAPITLSError(
                    method="POST",
                    url=login_url,
                    reason="tls_ca_file is set but use_tls is not.",
                )
            return None
        try:
            ssl_context = ssl.create_default_context(cafile=self.tls_ca_file)
        except OSError as exc:
            raise RestAPITLSError(
                method="POST",
                url=login_url,
                reason=f"could not load tls_ca_file '{self.tls_ca_file}': {exc}",
            ) from exc
        return aiohttp.TCPConnector(ssl=ssl_context)

    # Drops the local HTTP session and token without contacting the server. Private:
    # on its own it would leave the server-side session alive, so callers go through
    # `disconnect`, and `connect` uses it only before a session exists.
    async def _discard_session(self) -> None:
        self.logged_in = False
        self.json_web_token = None
        session, self._session = self._session, None
        if session is not None:
            session.headers.pop("Authorization", None)
            if getattr(session, "closed", False) is not True:
                await complete_cleanup(session.close())

    async def disconnect(self) -> None:
        """End the session on the server if logged in, then discard it locally.

        The local session and token are always discarded, so the client can
        `connect()` again afterwards. Safe to call when not logged in. A logout
        that fails because the server is unreachable or the session was already
        ended is ignored.

        Raises:
            RestAPIOperationError: If the server rejects logout with an HTTP
                error other than 401.
            RestAPIProtocolError: If the logout response has an unexpected
                status or a nonempty body that cannot be decoded as JSON.
        """
        try:
            if self.logged_in:
                try:
                    await self._post("/logout")
                except RestAPIConnectionError:
                    pass
                except RestAPIOperationError as exc:
                    if exc.status_code != 401:
                        raise
        finally:
            await self._discard_session()

    async def logout_user(self, user_id: str) -> None:
        """End the specified user session and invalidate its token.

        Requires the `LOGOUT_USER` permission.

        Raises:
            RestAPIOperationError: 404 `USER_NOT_FOUND_ERROR` if no session has that
                ID.
        """
        await self._post(f"/users/{_path_segment(user_id, 'user_id')}/logout")

    async def logout_user_account(self, user_account_id: str) -> None:
        """End every session of the specified user account.

        Requires the `LOGOUT_USER_ACCOUNT` permission.

        Raises:
            RestAPIOperationError: 404 `USER_ACCOUNT_NOT_FOUND_ERROR` if no user
                account has that ID.
        """
        await self._post(
            f"/user-accounts/{_path_segment(user_account_id, 'user_account_id')}/logout"
        )

    async def issue_websocket_ticket(self) -> WebsocketTicketModel:
        """Issue a single-use ticket that authenticates one websocket connection, to
        the events websocket or to a channel.

        Requires the `USE_EVENTS_WEBSOCKET` or the `USE_CHANNELS_WEBSOCKET` permission.

        Returns:
            The ticket and how many seconds it stays redeemable.

        Raises:
            RestAPIOperationError: 429 `TOO_MANY_REQUESTS_ERROR` if the rate limit
                (20 per minute per remote address) is exceeded.
            RestAPIOperationError: 503 `SERVICE_UNAVAILABLE_ERROR` if the server is
                holding too many unredeemed tickets; retry shortly.
        """
        return await self._request_model("POST", "/ws/tickets", WebsocketTicketModel)

    async def get_all_channels(
        self,
        ids: Collection[str] | None = None,
        id_prefix: str | None = None,
        search: str | None = None,
        limit: int | None = None,
        offset: int | None = None,
    ) -> list[ChannelModel]:
        """List open channels with their metadata, in the order they were opened.

        Requires the `USE_CHANNELS_WEBSOCKET` permission.

        Args:
            ids: Only return channels with these IDs, at most 100. IDs that do not exist
                are left out. An empty collection returns an empty list without a
                request.
            id_prefix: Only return channels whose ID starts with this. Case and hyphens
                do not matter.
            search: A channel has no text to search, so no channel matches any value.
            limit: The most channels to return, from 1 to 1000. All when `None`.
            offset: How many matching channels to skip.

        Returns:
            The matching channels.

        Raises:
            RestAPIOperationError: 422 `UNPROCESSABLE_ENTITY_ERROR` if the server
                rejects a parameter.
        """
        if ids is not None and not ids:
            return []
        return await self._request_model(
            "GET",
            "/ws/channels",
            _CHANNEL_LIST,
            params=_without_none(
                id=None if ids is None else list(ids),
                id_prefix=id_prefix,
                search=search,
                limit=limit,
                offset=offset,
            ),
        )

    async def get_channel(self, channel_id: str) -> ChannelModel:
        """Return the metadata of the specified open channel.

        Requires the `USE_CHANNELS_WEBSOCKET` permission.

        Returns:
            The channel's direction, content type, capacity, delivery, data, the state
            of each direction it carries, whether a peer is attached and the bytes
            buffered per direction.

        Raises:
            RestAPIOperationError: 404 `CHANNEL_NOT_FOUND_ERROR` if no open channel has
                the given ID.
        """
        return await self._request_model(
            "GET",
            f"/ws/channels/{_path_segment(channel_id, 'channel_id')}",
            ChannelModel,
        )

    async def get_server_release(self) -> ReleaseModel:
        """Return the server's version, release codename and release date.

        Requires the `READ_SERVER_RELEASE` permission.

        Returns:
            The release information. `datetime_released` is None for builds without
            a known release date (development versions, release candidates).
        """
        return await self._request_model("GET", "/server/release", ReleaseModel)

    async def get_server_config(self) -> ServerConfigResponseModel:
        """Return the server's active configuration.

        Requires the `READ_SERVER_CONFIG` permission.

        Returns:
            The configuration. Any password in `database` is redacted.
        """
        return await self._request_model(
            "GET", "/server/config", ServerConfigResponseModel
        )

    async def get_all_listener_templates(
        self,
        listener_type: str | None = None,
        ids: Collection[str] | None = None,
        id_prefix: str | None = None,
        search: str | None = None,
        sort: ListenerTemplateSort | None = None,
        limit: int | None = None,
        offset: int | None = None,
    ) -> list[ListenerTemplateModel]:
        """List registered listener templates and their declared options.

        Requires the `READ_ALL_LISTENER_TEMPLATES` permission. Every filter narrows the
        result; omitted ones do not filter.

        Args:
            listener_type: Only return listener templates of this listener type.
            ids: Only return listener templates with these IDs, at most 100. IDs that do
                not exist are left out. An empty collection returns an empty list
                without a request.
            id_prefix: Only return listener templates whose ID starts with this. Case
                and hyphens do not matter.
            search: Only return listener templates whose label, name or description
                contains this text, ignoring case.
            sort: `label`, the default, or `name`, or either of them with a leading `-`
                for descending.
            limit: The most listener templates to return, from 1 to 1000. All when
                `None`.
            offset: How many matching listener templates to skip.

        Returns:
            The matching listener templates.

        Raises:
            RestAPIOperationError: 422 `UNPROCESSABLE_ENTITY_ERROR` if the server
                rejects a parameter.
        """
        if ids is not None and not ids:
            return []
        return await self._request_model(
            "GET",
            "/listener-templates",
            _LISTENER_TEMPLATE_LIST,
            params=_without_none(
                listener_type=listener_type,
                id=None if ids is None else list(ids),
                id_prefix=id_prefix,
                search=search,
                sort=sort,
                limit=limit,
                offset=offset,
            ),
        )

    async def get_listener_template(
        self,
        listener_template_id: str,
    ) -> ListenerTemplateModel:
        """Get one listener template and its declared options.

        Requires the `READ_LISTENER_TEMPLATE` permission.

        Raises:
            RestAPIOperationError: 404 `LISTENER_TEMPLATE_NOT_FOUND_ERROR` if the
                template does not exist.
        """
        return await self._request_model(
            "GET",
            f"/listener-templates/{_path_segment(listener_template_id, 'listener_template_id')}",
            ListenerTemplateModel,
        )

    async def create_listener(
        self,
        listener_template_id: str,
        options: dict[str, JsonValue],
        name: str | None = None,
        description: str = "",
    ) -> ListenerModel:
        """Create a listener from a listener template.

        The listener is registered but not started: it is returned in the
        INITIALIZED state.

        Requires the `CREATE_LISTENER` permission.

        Args:
            options: Values for the template's declared
                options, keyed by option name. The server validates them against
                the template: every required option must be present, no
                undeclared option may be given, and each value must pass the
                option's type and constraint checks and the template's
                validating function. Nothing is created if validation fails.
            name: Display name for the listener. If None, the server
                generates a random human-readable name.
            description: Display description for the listener.

        Returns:
            The newly created listener.

        Raises:
            RestAPIOperationError: 404 `LISTENER_TEMPLATE_NOT_FOUND_ERROR` if the
                template does not exist.
            RestAPIOperationError: 422 `LISTENER_TEMPLATE_OPTION_NOT_FOUND_ERROR` if an
                option is not declared by the template.
            RestAPIOperationError: 422 `LISTENER_TEMPLATE_OPTION_VALUE_VALIDATION_ERROR`
                if an option value fails validation.
            RestAPIOperationError: 422 `MISSING_REQUIRED_LISTENER_TEMPLATE_OPTION_ERROR`
                if a required option is absent.
            RestAPIOperationError: 422 `LISTENER_TEMPLATE_VALIDATING_FUNCTION_ERROR` if
                the template's validating function rejects the option set.
        """
        # Keep display metadata outside `options` so templates may declare options
        # named `name` or `description` without colliding.
        return await self._request_model(
            "POST",
            "/listeners",
            ListenerModel,
            json={
                "listener_template_id": listener_template_id,
                "options": options,
                "name": name,
                "description": description,
            },
        )

    async def get_all_listeners(
        self,
        listener_type: str | None = None,
        status: Literal[
            "INITIALIZED",
            "STARTED",
            "RUNNING",
            "STOPPING",
            "COMPLETED",
            "STOPPED",
            "CANCELLED",
            "ERRORED",
            "FATAL",
        ]
        | None = None,
        ids: Collection[str] | None = None,
        id_prefix: str | None = None,
        search: str | None = None,
        sort: ListenerSort | None = None,
        limit: int | None = None,
        offset: int | None = None,
    ) -> list[ListenerModel]:
        """List listeners without their event log entries.

        The returned listeners carry the event log's total count and progress but an
        empty entries list. Use `get_listener` to read entries.

        Requires the `READ_ALL_LISTENERS` permission. Every filter narrows the result;
        omitted ones do not filter.

        Args:
            listener_type: Only return listeners of this listener type.
            status: Only return listeners in this state.
            ids: Only return listeners with these IDs, at most 100. IDs that do not
                exist are left out. An empty collection returns an empty list without a
                request.
            id_prefix: Only return listeners whose ID starts with this. Case and hyphens
                do not matter.
            search: Only return listeners whose name or description contains this text,
                ignoring case.
            sort: `datetime_created` for oldest first, the default, or `name`, or either
                of them with a leading `-` for descending.
            limit: The most listeners to return, from 1 to 1000. All when `None`.
            offset: How many matching listeners to skip.

        Returns:
            The matching listeners.

        Raises:
            RestAPIOperationError: 422 `UNPROCESSABLE_ENTITY_ERROR` if the server
                rejects a parameter.
        """
        if ids is not None and not ids:
            return []
        return await self._request_model(
            "GET",
            "/listeners",
            _LISTENER_LIST,
            params=_without_none(
                listener_type=listener_type,
                status=status,
                id=None if ids is None else list(ids),
                id_prefix=id_prefix,
                search=search,
                sort=sort,
                limit=limit,
                offset=offset,
            ),
        )

    async def get_listener(
        self,
        listener_id: str,
        limit: int | None = None,
        offset: int | None = None,
    ) -> ListenerModel:
        """Get one listener with a page of its event log entries.

        Requires the `READ_LISTENER` permission.

        Args:
            limit: Maximum number of event log entries to return. Must be greater
                than 0 and is capped at 1000 by the server. If None, the server
                default of 10 is used.
            offset: Position in the event log to start from. Negative values count
                from the end. If None, the most recent `limit` entries are returned.

        Raises:
            RestAPIOperationError: 404 `LISTENER_NOT_FOUND_ERROR` if the listener does
                not exist.
        """
        return await self._request_model(
            "GET",
            f"/listeners/{_path_segment(listener_id, 'listener_id')}",
            ListenerModel,
            params=self._build_event_log_params(limit, offset),
        )

    async def update_listener(
        self,
        listener_id: str,
        name: str | None = None,
        description: str | None = None,
        parameters: dict[str, JsonValue] | None = None,
    ) -> ListenerModel:
        """Update a listener's name, description or parameters.

        Parameter changes are validated as a whole and applied atomically. Keys left
        out of `parameters` keep their current values.

        Requires the `UPDATE_LISTENER` permission.

        Args:
            name: New name. Omit to keep the current one.
            description: New description. Omit to keep the current one.
            parameters: New values of the parameters to change, keyed by parameter
                name. Omit to keep the current ones.

        Returns:
            The listener after the update.

        Raises:
            RestAPIOperationError: 404 `LISTENER_NOT_FOUND_ERROR` if the listener does
                not exist.
            RestAPIOperationError: 409 `LISTENER_ALREADY_RUNNING_ERROR` if `parameters`
                is given while the listener is starting, running or stopping.
            RestAPIOperationError: 422 `INVALID_LISTENER_PARAMETER_NAME_ERROR` if a
                parameter is not declared by the listener's template.
            RestAPIOperationError: 422 `INVALID_LISTENER_PARAMETER_VALUE_ERROR` if a
                parameter value fails validation.
        """
        return await self._request_model(
            "PATCH",
            f"/listeners/{_path_segment(listener_id, 'listener_id')}",
            ListenerModel,
            json=_without_none(
                name=name, description=description, parameters=parameters
            ),
        )

    async def delete_listener(self, listener_id: str) -> None:
        """Permanently remove a listener from the server.

        Requires the `DELETE_LISTENER` permission.

        Raises:
            RestAPIOperationError: 404 `LISTENER_NOT_FOUND_ERROR` if the listener does
                not exist.
            RestAPIOperationError: 409 `LISTENER_ALREADY_RUNNING_ERROR` if the listener
                is starting, running or stopping.
        """
        await self._delete(f"/listeners/{_path_segment(listener_id, 'listener_id')}")

    async def start_listener(self, listener_id: str) -> ListenerModel:
        """Request startup of a listener.

        The server accepts the request (202) without waiting for the listener to
        finish starting, so the returned listener may still be STARTED rather than
        RUNNING. Poll `get_listener` or subscribe to events to see it reach
        RUNNING.

        Requires the `START_LISTENER` permission.

        Returns:
            The listener as it stands once the start request is accepted.

        Raises:
            RestAPIOperationError: 404 `LISTENER_NOT_FOUND_ERROR` if the listener does
                not exist.
            RestAPIOperationError: 409 `LISTENER_ALREADY_RUNNING_ERROR` if the listener
                is already running.
            RestAPIOperationError: 409 `LISTENER_START_ERROR` if the listener refuses to
                start, or does not start within 30 seconds.
            RestAPIOperationError: 500 `INTERNAL_SERVER_ERROR` if the listener's startup
                hook fails unexpectedly, leaving it in the FATAL state.
        """
        return await self._request_model(
            "POST",
            f"/listeners/{_path_segment(listener_id, 'listener_id')}/start",
            ListenerModel,
        )

    async def stop_listener(self, listener_id: str) -> ListenerModel:
        """Request a graceful stop of a running listener.

        The listener's stop hook runs and may refuse the stop, in which case the
        listener stays running. Use `cancel_listener` to abort a run immediately
        instead.

        Requires the `STOP_LISTENER` permission.

        Returns:
            The listener after the stop was accepted (state STOPPED).

        Raises:
            RestAPIOperationError: 404 `LISTENER_NOT_FOUND_ERROR` if the listener does
                not exist.
            RestAPIOperationError: 409 `LISTENER_NOT_RUNNING_ERROR` if the listener is
                not running.
            RestAPIOperationError: 409 `LISTENER_STOP_ERROR` if the listener refuses to
                stop, or does not stop within 30 seconds.
            RestAPIOperationError: 500 `INTERNAL_SERVER_ERROR` if the listener's stop
                hook fails unexpectedly, leaving it in the FATAL state.
        """
        return await self._request_model(
            "POST",
            f"/listeners/{_path_segment(listener_id, 'listener_id')}/stop",
            ListenerModel,
        )

    async def cancel_listener(self, listener_id: str) -> ListenerModel:
        """Abort a running listener immediately.

        Unlike a stop, a cancel cancels the listener's running task directly and
        does not give the listener a chance to refuse. Use
        `stop_listener` for a graceful stop.

        Requires the `CANCEL_LISTENER` permission.

        Returns:
            The listener after the cancel, normally in the CANCELLED state.

        Raises:
            RestAPIOperationError: 404 `LISTENER_NOT_FOUND_ERROR` if the listener does
                not exist.
            RestAPIOperationError: 409 `LISTENER_NOT_RUNNING_ERROR` if the listener is
                not running.
            RestAPIOperationError: 409 `LISTENER_STOP_ERROR` if the listener does not
                end within 30 seconds of being cancelled.
            RestAPIOperationError: 500 `INTERNAL_SERVER_ERROR` if the listener's cancel
                hook fails unexpectedly, leaving it in the FATAL state.
        """
        return await self._request_model(
            "POST",
            f"/listeners/{_path_segment(listener_id, 'listener_id')}/cancel",
            ListenerModel,
        )

    async def get_all_agent_templates(
        self,
        agent_type: str | None = None,
        ids: Collection[str] | None = None,
        id_prefix: str | None = None,
        search: str | None = None,
        sort: AgentTemplateSort | None = None,
        limit: int | None = None,
        offset: int | None = None,
    ) -> list[AgentTemplateModel]:
        """List registered agent templates and their declared options.

        Requires the `READ_ALL_AGENT_TEMPLATES` permission. Every filter narrows the
        result; omitted ones do not filter.

        Args:
            agent_type: Only return agent templates of this agent type.
            ids: Only return agent templates with these IDs, at most 100. IDs that do
                not exist are left out. An empty collection returns an empty list
                without a request.
            id_prefix: Only return agent templates whose ID starts with this. Case and
                hyphens do not matter.
            search: Only return agent templates whose label, name or description
                contains this text, ignoring case.
            sort: `label`, the default, or `name`, or either of them with a leading `-`
                for descending.
            limit: The most agent templates to return, from 1 to 1000. All when `None`.
            offset: How many matching agent templates to skip.

        Returns:
            The matching agent templates.

        Raises:
            RestAPIOperationError: 422 `UNPROCESSABLE_ENTITY_ERROR` if the server
                rejects a parameter.
        """
        if ids is not None and not ids:
            return []
        return await self._request_model(
            "GET",
            "/agent-templates",
            _AGENT_TEMPLATE_LIST,
            params=_without_none(
                agent_type=agent_type,
                id=None if ids is None else list(ids),
                id_prefix=id_prefix,
                search=search,
                sort=sort,
                limit=limit,
                offset=offset,
            ),
        )

    async def get_agent_template(
        self,
        agent_template_id: str,
    ) -> AgentTemplateModel:
        """Get one agent template and its declared options.

        Requires the `READ_AGENT_TEMPLATE` permission.

        Raises:
            RestAPIOperationError: 404 `AGENT_TEMPLATE_NOT_FOUND_ERROR` if the template
                does not exist.
        """
        return await self._request_model(
            "GET",
            f"/agent-templates/{_path_segment(agent_template_id, 'agent_template_id')}",
            AgentTemplateModel,
        )

    async def create_agent_generator(
        self,
        agent_template_id: str,
        options: dict[str, JsonValue],
        name: str | None = None,
        description: str = "",
    ) -> AgentGeneratorModel:
        """Create an agent generator from an agent template.

        The agent generator is registered but not started: it is returned in the
        INITIALIZED state.

        Requires the `CREATE_AGENT_GENERATOR` permission.

        Args:
            options: Values for the template's declared
                options, keyed by option name. The server validates them against
                the template: every required option must be present, no
                undeclared option may be given, and each value must pass the
                option's type and constraint checks and the template's
                validating function. Nothing is created if validation fails.
            name: Display name for the agent generator. If None, the server
                generates a random human-readable name.
            description: Display description for the agent generator.

        Returns:
            The newly created agent generator.

        Raises:
            RestAPIOperationError: 404 `AGENT_TEMPLATE_NOT_FOUND_ERROR` if the template
                does not exist.
            RestAPIOperationError: 422 `AGENT_TEMPLATE_OPTION_NOT_FOUND_ERROR` if an
                option is not declared by the template.
            RestAPIOperationError: 422 `AGENT_TEMPLATE_OPTION_VALUE_VALIDATION_ERROR` if
                an option value fails validation.
            RestAPIOperationError: 422 `MISSING_REQUIRED_AGENT_TEMPLATE_OPTION_ERROR` if
                a required option is absent.
            RestAPIOperationError: 422 `AGENT_TEMPLATE_VALIDATING_FUNCTION_ERROR` if the
                template's validating function rejects the option set.
        """
        # Keep display metadata outside `options` so templates may declare options
        # named `name` or `description` without colliding.
        return await self._request_model(
            "POST",
            "/agent-generators",
            AgentGeneratorModel,
            json={
                "agent_template_id": agent_template_id,
                "options": options,
                "name": name,
                "description": description,
            },
        )

    async def get_all_agent_generators(
        self,
        agent_type: str | None = None,
        status: Literal[
            "INITIALIZED",
            "STARTED",
            "RUNNING",
            "STOPPING",
            "COMPLETED",
            "STOPPED",
            "CANCELLED",
            "ERRORED",
            "FATAL",
        ]
        | None = None,
        ids: Collection[str] | None = None,
        id_prefix: str | None = None,
        search: str | None = None,
        sort: AgentGeneratorSort | None = None,
        limit: int | None = None,
        offset: int | None = None,
    ) -> list[AgentGeneratorModel]:
        """List agent generators without their event log entries.

        The returned generators carry the event log's total count and progress but an
        empty entries list. Use `get_agent_generator` to read entries.

        Requires the `READ_ALL_AGENT_GENERATORS` permission. Every filter narrows the
        result; omitted ones do not filter.

        Args:
            agent_type: Only return agent generators of this agent type.
            status: Only return agent generators in this state.
            ids: Only return agent generators with these IDs, at most 100. IDs that do
                not exist are left out. An empty collection returns an empty list
                without a request.
            id_prefix: Only return agent generators whose ID starts with this. Case and
                hyphens do not matter.
            search: Only return agent generators whose name or description contains this
                text, ignoring case.
            sort: `datetime_created` for oldest first, the default, or `name`, or either
                of them with a leading `-` for descending.
            limit: The most agent generators to return, from 1 to 1000. All when `None`.
            offset: How many matching agent generators to skip.

        Returns:
            The matching agent generators.

        Raises:
            RestAPIOperationError: 422 `UNPROCESSABLE_ENTITY_ERROR` if the server
                rejects a parameter.
        """
        if ids is not None and not ids:
            return []
        return await self._request_model(
            "GET",
            "/agent-generators",
            _AGENT_GENERATOR_LIST,
            params=_without_none(
                agent_type=agent_type,
                status=status,
                id=None if ids is None else list(ids),
                id_prefix=id_prefix,
                search=search,
                sort=sort,
                limit=limit,
                offset=offset,
            ),
        )

    async def get_agent_generator(
        self,
        agent_generator_id: str,
        limit: int | None = None,
        offset: int | None = None,
    ) -> AgentGeneratorModel:
        """Get one agent generator with a page of its event log entries.

        Requires the `READ_AGENT_GENERATOR` permission.

        Args:
            limit: Maximum number of event log entries to return. Must be greater
                than 0 and is capped at 1000 by the server. If None, the server
                default of 10 is used.
            offset: Position in the event log to start from. Negative values count
                from the end. If None, the most recent `limit` entries are returned.

        Raises:
            RestAPIOperationError: 404 `AGENT_GENERATOR_NOT_FOUND_ERROR` if the agent
                generator does not exist.
        """
        return await self._request_model(
            "GET",
            f"/agent-generators/{_path_segment(agent_generator_id, 'agent_generator_id')}",
            AgentGeneratorModel,
            params=self._build_event_log_params(limit, offset),
        )

    async def update_agent_generator(
        self,
        agent_generator_id: str,
        name: str | None = None,
        description: str | None = None,
        parameters: dict[str, JsonValue] | None = None,
    ) -> AgentGeneratorModel:
        """Update an agent generator's name, description or parameters.

        Parameter changes are validated as a whole and applied atomically. Keys left
        out of `parameters` keep their current values.

        Requires the `UPDATE_AGENT_GENERATOR` permission.

        Args:
            name: New name. Omit to keep the current one.
            description: New description. Omit to keep the current one.
            parameters: New values of the parameters to change, keyed by parameter
                name. Omit to keep the current ones.

        Returns:
            The agent generator after the update.

        Raises:
            RestAPIOperationError: 404 `AGENT_GENERATOR_NOT_FOUND_ERROR` if the agent
                generator does not exist.
            RestAPIOperationError: 409 `AGENT_GENERATOR_ALREADY_RUNNING_ERROR` if
                `parameters` is given while the agent generator is starting, running or
                stopping.
            RestAPIOperationError: 422 `INVALID_AGENT_GENERATOR_PARAMETER_NAME_ERROR` if
                a parameter is not declared by the generator's template.
            RestAPIOperationError: 422 `INVALID_AGENT_GENERATOR_PARAMETER_VALUE_ERROR`
                if a parameter value fails validation.
        """
        return await self._request_model(
            "PATCH",
            f"/agent-generators/{_path_segment(agent_generator_id, 'agent_generator_id')}",
            AgentGeneratorModel,
            json=_without_none(
                name=name, description=description, parameters=parameters
            ),
        )

    async def delete_agent_generator(
        self,
        agent_generator_id: str,
    ) -> None:
        """Permanently remove an agent generator from the server.

        Requires the `DELETE_AGENT_GENERATOR` permission.

        Raises:
            RestAPIOperationError: 404 `AGENT_GENERATOR_NOT_FOUND_ERROR` if the agent
                generator does not exist.
            RestAPIOperationError: 409 `AGENT_GENERATOR_ALREADY_RUNNING_ERROR` if the
                agent generator is starting, running or stopping.
        """
        await self._delete(
            f"/agent-generators/{_path_segment(agent_generator_id, 'agent_generator_id')}"
        )

    async def start_agent_generator(
        self,
        agent_generator_id: str,
    ) -> None:
        """Request startup of an agent generator.

        The server accepts the request (202) without waiting for the generator to
        finish starting and returns no body. Poll
        `get_agent_generator` or subscribe to events to see it
        reach RUNNING.

        Requires the `START_AGENT_GENERATOR` permission.

        Raises:
            RestAPIOperationError: 404 `AGENT_GENERATOR_NOT_FOUND_ERROR` if the agent
                generator does not exist.
            RestAPIOperationError: 409 `AGENT_GENERATOR_ALREADY_RUNNING_ERROR` if the
                agent generator is already running.
            RestAPIOperationError: 409 `AGENT_GENERATOR_START_ERROR` if the agent
                generator refuses to start, or does not start within 30 seconds.
            RestAPIOperationError: 500 `INTERNAL_SERVER_ERROR` if the generator's
                startup hook fails unexpectedly, leaving it in the FATAL state.
        """
        await self._post(
            f"/agent-generators/{_path_segment(agent_generator_id, 'agent_generator_id')}/start"
        )

    async def stop_agent_generator(
        self,
        agent_generator_id: str,
    ) -> None:
        """Request a graceful stop of a running agent generator.

        The generator's stop hook runs and may refuse the stop, in which case it
        stays running. Returns no body. Use
        `cancel_agent_generator` to abort a run immediately
        instead.

        Requires the `STOP_AGENT_GENERATOR` permission.

        Raises:
            RestAPIOperationError: 404 `AGENT_GENERATOR_NOT_FOUND_ERROR` if the agent
                generator does not exist.
            RestAPIOperationError: 409 `AGENT_GENERATOR_NOT_RUNNING_ERROR` if the agent
                generator is not running.
            RestAPIOperationError: 409 `AGENT_GENERATOR_STOP_ERROR` if the agent
                generator refuses to stop, or does not stop within 30 seconds.
            RestAPIOperationError: 500 `INTERNAL_SERVER_ERROR` if the generator's stop
                hook fails unexpectedly, leaving it in the FATAL state.
        """
        await self._post(
            f"/agent-generators/{_path_segment(agent_generator_id, 'agent_generator_id')}/stop"
        )

    async def cancel_agent_generator(
        self,
        agent_generator_id: str,
    ) -> None:
        """Abort a running agent generator immediately.

        Unlike a stop, a cancel cancels the generator's running task directly and
        does not give it a chance to refuse. Returns no body. Use
        `stop_agent_generator` for a graceful stop.

        Requires the `CANCEL_AGENT_GENERATOR` permission.

        Raises:
            RestAPIOperationError: 404 `AGENT_GENERATOR_NOT_FOUND_ERROR` if the agent
                generator does not exist.
            RestAPIOperationError: 409 `AGENT_GENERATOR_NOT_RUNNING_ERROR` if the agent
                generator is not running.
            RestAPIOperationError: 409 `AGENT_GENERATOR_STOP_ERROR` if the agent
                generator does not end within 30 seconds of being cancelled.
            RestAPIOperationError: 500 `INTERNAL_SERVER_ERROR` if the generator's cancel
                hook fails unexpectedly, leaving it in the FATAL state.
        """
        await self._post(
            f"/agent-generators/{_path_segment(agent_generator_id, 'agent_generator_id')}/cancel"
        )

    async def get_all_remote_providers(
        self,
        ids: Collection[str] | None = None,
        id_prefix: str | None = None,
        search: str | None = None,
        limit: int | None = None,
        offset: int | None = None,
    ) -> list[RemoteProviderSummaryModel]:
        """List the remote providers that are connected to the server, in the order they
        connected.

        Requires the `READ_ALL_REMOTE_PROVIDERS` permission.

        Args:
            ids: Only return providers with these IDs, at most 100. IDs that do not
                exist are left out. An empty collection returns an empty list without a
                request.
            id_prefix: Only return providers whose ID starts with this. Case and hyphens
                do not matter.
            search: Only return providers whose provider name contains this text,
                ignoring case.
            limit: The most providers to return, from 1 to 1000. All when `None`.
            offset: How many matching providers to skip.

        Returns:
            A summary of every matching provider. Empty if the server does not let
            remote providers connect.

        Raises:
            RestAPIOperationError: 422 `UNPROCESSABLE_ENTITY_ERROR` if the server
                rejects a parameter.
        """
        if ids is not None and not ids:
            return []
        return await self._request_model(
            "GET",
            "/remote-providers",
            _REMOTE_PROVIDER_LIST,
            params=_without_none(
                id=None if ids is None else list(ids),
                id_prefix=id_prefix,
                search=search,
                limit=limit,
                offset=offset,
            ),
        )

    async def get_remote_provider(self, provider_id: str) -> RemoteProviderModel:
        """Return the specified remote provider with its registered templates.

        Requires the `READ_REMOTE_PROVIDER` permission.

        Raises:
            RestAPIOperationError: 404 `REMOTE_PROVIDER_NOT_FOUND_ERROR` if no connected
                provider has the given provider ID.
        """
        return await self._request_model(
            "GET",
            f"/remote-providers/{_path_segment(provider_id, 'provider_id')}",
            RemoteProviderModel,
        )

    async def get_all_agents(
        self,
        agent_type: str | None = None,
        status: Literal["ACTIVE", "INACTIVE", "UNREACHABLE", "ORPHANED"] | None = None,
        listener_id: str | None = None,
        ids: Collection[str] | None = None,
        id_prefix: str | None = None,
        search: str | None = None,
        sort: AgentSort | None = None,
        limit: int | None = None,
        offset: int | None = None,
    ) -> list[AgentModel]:
        """List registered agents.

        Requires the `READ_ALL_AGENTS` permission. Every filter narrows the result;
        omitted ones do not filter.

        Args:
            agent_type: Only return agents of this agent type.
            status: Only return agents in this status.
            listener_id: Only return agents connected to this listener.
            ids: Only return agents with these IDs, at most 100. IDs that do not exist
                are left out. An empty collection returns an empty list without a request.
            id_prefix: Only return agents whose ID starts with this. Case and hyphens do
                not matter.
            search: Only return agents whose name, description, hostname, user, remote IP
                or local IP contains this text, ignoring case.
            sort: `datetime_first_checked_in` for the earliest first check-in first, the
                default, `datetime_last_checked_in` or `name`, or any of them with a
                leading `-` for descending.
            limit: The most agents to return, from 1 to 1000. All when `None`.
            offset: How many matching agents to skip.

        Returns:
            The matching agents.

        Raises:
            RestAPIOperationError: 422 `UNPROCESSABLE_ENTITY_ERROR` if the server
                rejects a parameter.
        """
        if ids is not None and not ids:
            return []
        return await self._request_model(
            "GET",
            "/agents",
            _AGENT_LIST,
            params=_without_none(
                agent_type=agent_type,
                status=status,
                listener_id=listener_id,
                id=None if ids is None else list(ids),
                id_prefix=id_prefix,
                search=search,
                sort=sort,
                limit=limit,
                offset=offset,
            ),
        )

    async def get_agent(self, agent_id: str) -> AgentModel:
        """Return the specified agent.

        Requires the `READ_AGENT` permission.

        Raises:
            RestAPIOperationError: 404 `AGENT_NOT_FOUND_ERROR` if no agent has the
                given ID.
        """
        return await self._request_model(
            "GET", f"/agents/{_path_segment(agent_id, 'agent_id')}", AgentModel
        )

    async def update_agent(
        self,
        agent_id: str,
        name: str | None = None,
        description: str | None = None,
    ) -> AgentModel:
        """Update the name and/or description of the specified agent.

        Requires the `UPDATE_AGENT` permission.

        Args:
            name: New name. Omit to keep the current one.
            description: New description. Omit to keep the current one.

        Returns:
            The agent with the update applied.

        Raises:
            RestAPIOperationError: 404 `AGENT_NOT_FOUND_ERROR` if no agent has the
                given ID.
        """
        return await self._request_model(
            "PATCH",
            f"/agents/{_path_segment(agent_id, 'agent_id')}",
            AgentModel,
            json=_without_none(name=name, description=description),
        )

    async def delete_agent(self, agent_id: str) -> None:
        """Remove the specified agent from the server, whether or not it is active.

        The agent's queued and running tasks are marked errored.

        Requires the `DELETE_AGENT` permission.

        Raises:
            RestAPIOperationError: 404 `AGENT_NOT_FOUND_ERROR` if no agent has the
                given ID.
        """
        await self._delete(f"/agents/{_path_segment(agent_id, 'agent_id')}")

    async def task_agent(
        self,
        agent_id: str,
        command: str,
        arguments: dict[str, JsonValue],
    ) -> TaskModel:
        """Validate a command and queue it as a task for the specified agent.

        The task is not run when this returns. Poll `get_task` for its status and
        event log. A rejected tasking creates no task.

        Requires the `TASK_AGENT` permission.

        Args:
            command: Name of a command in the agent's `capabilities`.
            arguments: Command options keyed by option name. Omitted optional options
                take their declared defaults.

        Returns:
            The new task, in the `QUEUED` state.

        Raises:
            RestAPIOperationError: 404 `AGENT_NOT_FOUND_ERROR` if no agent has the
                given ID.
            RestAPIOperationError: 422 `AGENT_CAPABILITY_NOT_FOUND_ERROR` if `command`
                is not in the agent's `capabilities`.
            RestAPIOperationError: 422 `MISSING_REQUIRED_AGENT_CAPABILITY_OPTION_ERROR`
                if a required option is absent from `arguments`.
            RestAPIOperationError: 422 `AGENT_CAPABILITY_OPTION_NOT_FOUND_ERROR` if
                `arguments` names an unknown option.
            RestAPIOperationError: 422 `AGENT_CAPABILITY_OPTION_VALUE_VALIDATION_ERROR`
                if an option value fails type or constraint validation.
            RestAPIOperationError: 422 `AGENT_CAPABILITY_VALIDATING_FUNCTION_ERROR` if
                the command rejects the resolved arguments.
        """
        return await self._request_model(
            "POST",
            f"/agents/{_path_segment(agent_id, 'agent_id')}/tasks",
            TaskModel,
            json={"command": command, "arguments": arguments},
        )

    async def get_all_tasks(
        self,
        agent_id: str | None = None,
        status: Literal[
            "QUEUED", "RUNNING", "SUCCEEDED", "FAILED", "ERRORED", "CANCELLED"
        ]
        | None = None,
        ids: Collection[str] | None = None,
        id_prefix: str | None = None,
        search: str | None = None,
        sort: TaskSort | None = None,
        limit: int | None = None,
        offset: int | None = None,
    ) -> list[TaskModel]:
        """List tasks across all agents, without their event log entries.

        Requires the `READ_ALL_TASKS` permission.

        Args:
            agent_id: Only return tasks of this agent.
            status: Only return tasks in this state.
            ids: Only return tasks with these IDs, at most 100. IDs that do not exist are
                left out. An empty collection returns an empty list without a request.
            id_prefix: Only return tasks whose ID starts with this. Case and hyphens do
                not matter.
            search: Only return tasks whose command contains this text, ignoring case.
            sort: `datetime_created` for oldest first, the default, or
                `-datetime_created` for newest first.
            limit: The most tasks to return, from 1 to 1000. All when `None`.
            offset: How many matching tasks to skip.

        Returns:
            The matching tasks. Use `get_task` to read a task's event log.

        Raises:
            RestAPIOperationError: 422 `UNPROCESSABLE_ENTITY_ERROR` if the server
                rejects a parameter.
        """
        if ids is not None and not ids:
            return []
        return await self._request_model(
            "GET",
            "/tasks",
            _TASK_LIST,
            params=_without_none(
                agent_id=agent_id,
                status=status,
                id=None if ids is None else list(ids),
                id_prefix=id_prefix,
                search=search,
                sort=sort,
                limit=limit,
                offset=offset,
            ),
        )

    async def get_task(
        self,
        task_id: str,
        limit: int | None = None,
        offset: int | None = None,
    ) -> TaskModel:
        """Return the specified task with a page of its event log entries.

        Requires the `READ_TASK` permission.

        Args:
            limit: Maximum number of event log entries to return. The server defaults
                to 10 and caps values above 1000.
            offset: Position of the first event log entry to return. Negative values
                count from the end. When `None`, the last `limit` entries are returned.

        Returns:
            The task, its status and the requested page of its event log.

        Raises:
            RestAPIOperationError: 404 `TASK_NOT_FOUND_ERROR` if no task has the given
                ID.
        """
        return await self._request_model(
            "GET",
            f"/tasks/{_path_segment(task_id, 'task_id')}",
            TaskModel,
            params=self._build_event_log_params(limit, offset),
        )

    async def cancel_task(self, task_id: str) -> None:
        """Cancel the specified queued or running task so it ends as CANCELLED.

        Requires the `CANCEL_TASK` permission. The task ends shortly
        after this returns; a result its capability produced first still wins.

        Raises:
            RestAPIOperationError: 404 `TASK_NOT_FOUND_ERROR` if no task has the given
                ID.
            RestAPIOperationError: 409 `TASK_NOT_CANCELLABLE_ERROR` if the task has
                already finished.
        """
        await self._post(f"/tasks/{_path_segment(task_id, 'task_id')}/cancel")

    async def delete_task(self, task_id: str) -> None:
        """Delete the specified task.

        Requires the `DELETE_TASK` permission.

        Raises:
            RestAPIOperationError: 404 `TASK_NOT_FOUND_ERROR` if no task has the given
                ID.
            RestAPIOperationError: 409 `TASK_NOT_DELETABLE_ERROR` if the task is
                `QUEUED` or `RUNNING`.
        """
        await self._delete(f"/tasks/{_path_segment(task_id, 'task_id')}")

    async def ingest_credential(
        self,
        secret: str,
        secret_type: CredentialType,
        username: str | None = None,
        realm: str | None = None,
        status: CredentialStatus = CredentialStatus.UNVERIFIED,
        description: str = "",
        tags: list[str] | None = None,
        credential_data: dict[str, JsonValue] | None = None,
        agent_id: str | None = None,
        task_id: str | None = None,
        artifact_id: str | None = None,
        host: str | None = None,
        origin: str = "",
    ) -> CredentialIngestResultModel:
        """Ingest a single harvested credential, deduplicating by identity.

        Requires the `CREATE_CREDENTIAL` permission. A credential whose identity
        (`realm`, `username`, `secret_type`, secret) already exists is merged into the
        existing record rather than duplicated; the result's `created` says which
        happened.

        Args:
            secret: The plaintext secret. Never empty.
            secret_type: The kind of secret, e.g. `CredentialType.PASSWORD`.
            username: The account the secret is for, or `None`.
            realm: The scope the secret is valid in, such as a domain, or `None`.
            status: The verification status; defaults to `UNVERIFIED`.
            description: Free-form note. Merging keeps an existing one.
            tags: Labels. Merging adds the new ones to the existing ones.
            credential_data: Extra structured, JSON-serializable fields.
            agent_id: The agent that harvested the secret; attributed as a sighting.
            task_id: The task the secret was harvested by.
            artifact_id: The artifact the secret was harvested from.
            host: The host the secret was harvested from.
            origin: A free-form label for where the secret came from.

        Returns:
            The stored credential and whether it was newly created.

        Raises:
            RestAPIOperationError: 422 `EMPTY_CREDENTIAL_SECRET_ERROR` if `secret` is
                empty.
            RestAPIOperationError: 422 `INVALID_CREDENTIAL_FIELD_ERROR` if any field
                fails validation.
            RestAPIOperationError: 422 `UNKNOWN_CREDENTIAL_AGENT_ERROR` if `agent_id`
                names no registered agent.
            RestAPIOperationError: 422 `UNPROCESSABLE_ENTITY_ERROR` if an argument has
                the wrong type, such as an ID that is not a UUID.
        """
        return await self._request_model(
            "POST",
            "/credentials",
            CredentialIngestResultModel,
            json={
                "secret": secret,
                "secret_type": secret_type,
                "username": username,
                "realm": realm,
                "status": status,
                "description": description,
                "tags": tags if tags is not None else [],
                "credential_data": credential_data,
                "agent_id": agent_id,
                "task_id": task_id,
                "artifact_id": artifact_id,
                "host": host,
                "origin": origin,
            },
        )

    async def ingest_credentials(
        self,
        items: list[dict[str, JsonValue]],
    ) -> CredentialBulkIngestResultModel:
        """Ingest a batch of harvested credentials in one transaction.

        Requires the `CREATE_CREDENTIAL` permission. Each item takes the same fields as
        `ingest_credential`. Identities already present are merged; the result reports
        how many were created and how many merged. The whole batch fails if any item is
        invalid.

        Args:
            items: The credentials to ingest, each a mapping of the `ingest_credential`
                fields (`secret` and `secret_type` are required).

        Returns:
            The created and merged counts and the resulting credentials.

        Raises:
            RestAPIOperationError: 422 `EMPTY_CREDENTIAL_SECRET_ERROR`,
                `INVALID_CREDENTIAL_FIELD_ERROR` or `UNKNOWN_CREDENTIAL_AGENT_ERROR` if
                any item fails validation.
            RestAPIOperationError: 422 `UNPROCESSABLE_ENTITY_ERROR` if an item lacks a
                required field or a field has the wrong type.
        """
        return await self._request_model(
            "POST",
            "/credentials/batch",
            CredentialBulkIngestResultModel,
            json={"items": items},
        )

    async def get_all_credentials(
        self,
        realm: str | None = None,
        username: str | None = None,
        secret_type: CredentialType | None = None,
        status: CredentialStatus | None = None,
        tag: str | None = None,
        secret_hash: str | None = None,
        agent_id: str | None = None,
        artifact_id: str | None = None,
        ids: Collection[str] | None = None,
        id_prefix: str | None = None,
        search: str | None = None,
        sort: CredentialSort | None = None,
        limit: int | None = None,
        offset: int | None = None,
    ) -> list[CredentialModel]:
        """List harvested credentials, without their secrets.

        Requires the `READ_ALL_CREDENTIALS` permission, and `REVEAL_CREDENTIAL_SECRET`
        to filter by `secret_hash`. Every filter narrows the result; omitted ones do not
        filter.

        Args:
            realm: Only return credentials in this realm.
            username: Only return credentials for this username.
            secret_type: Only return credentials of this type.
            status: Only return credentials in this status.
            tag: Only return credentials carrying this tag.
            secret_hash: Only return credentials whose secret has this SHA-256 hash.
            agent_id: Only return credentials with a sighting attributed to this agent.
            artifact_id: Only return credentials with a sighting from this artifact.
            ids: Only return credentials with these IDs, at most 100. IDs that do not
                exist are left out. An empty collection returns an empty list without a
                request.
            id_prefix: Only return credentials whose ID starts with this. Case and
                hyphens do not matter.
            search: Only return credentials whose realm, username or description contains
                this text, ignoring case.
            sort: `datetime_first_seen` for the earliest first seen first, the default,
                `datetime_last_seen` or `username`, or any of them with a leading `-`
                for descending.
            limit: The most credentials to return, from 1 to 1000. All when `None`.
            offset: How many matching credentials to skip.

        Returns:
            The matching credentials. Use `get_credential_secret` to read a secret.

        Raises:
            RestAPIOperationError: 422 `UNPROCESSABLE_ENTITY_ERROR` if the server
                rejects a parameter.
            RestAPIOperationError: 422 `INVALID_CREDENTIAL_FIELD_ERROR` if a filter's
                text holds a NUL or cannot be encoded as UTF-8.
        """
        if ids is not None and not ids:
            return []
        return await self._request_model(
            "GET",
            "/credentials",
            _CREDENTIAL_LIST,
            params=_without_none(
                realm=realm,
                username=username,
                secret_type=secret_type,
                status=status,
                tag=tag,
                secret_hash=secret_hash,
                agent_id=agent_id,
                artifact_id=artifact_id,
                id=None if ids is None else list(ids),
                id_prefix=id_prefix,
                search=search,
                sort=sort,
                limit=limit,
                offset=offset,
            ),
        )

    async def get_credential(self, credential_id: str) -> CredentialModel:
        """Return the specified credential's metadata, without its secret.

        Requires the `READ_CREDENTIAL` permission.

        Raises:
            RestAPIOperationError: 404 `CREDENTIAL_NOT_FOUND_ERROR` if no credential has
                the given ID.
        """
        return await self._request_model(
            "GET",
            f"/credentials/{_path_segment(credential_id, 'credential_id')}",
            CredentialModel,
        )

    async def get_credential_secret(self, credential_id: str) -> CredentialSecretModel:
        """Return the specified credential's plaintext secret, its hash and its length.

        Requires the `REVEAL_CREDENTIAL_SECRET` permission, which is distinct from, and
        more privileged than, `READ_CREDENTIAL`.

        Raises:
            RestAPIOperationError: 404 `CREDENTIAL_NOT_FOUND_ERROR` if no credential has
                the given ID.
        """
        return await self._request_model(
            "GET",
            f"/credentials/{_path_segment(credential_id, 'credential_id')}/secret",
            CredentialSecretModel,
        )

    async def get_credential_sightings(
        self, credential_id: str
    ) -> list[CredentialSightingModel]:
        """List every recorded sighting of the specified credential, oldest first.

        Requires the `READ_CREDENTIAL` permission.

        Raises:
            RestAPIOperationError: 404 `CREDENTIAL_NOT_FOUND_ERROR` if no credential has
                the given ID.
        """
        return await self._request_model(
            "GET",
            f"/credentials/{_path_segment(credential_id, 'credential_id')}/sightings",
            _CREDENTIAL_SIGHTING_LIST,
        )

    async def update_credential(
        self,
        credential_id: str,
        status: CredentialStatus | None = None,
        description: str | None = None,
        tags: list[str] | None = None,
        credential_data: dict[str, JsonValue] | None = None,
    ) -> CredentialModel:
        """Update a credential's status, description, tags or structured data.

        Requires the `UPDATE_CREDENTIAL` permission. Only the arguments that are not
        `None` are changed; pass an empty `tags` list or `credential_data` mapping to
        clear it.

        Returns:
            The updated credential.

        Raises:
            RestAPIOperationError: 404 `CREDENTIAL_NOT_FOUND_ERROR` if no credential has
                the given ID.
            RestAPIOperationError: 422 `INVALID_CREDENTIAL_FIELD_ERROR` if any field
                fails validation.
        """
        body = _without_none(
            status=status,
            description=description,
            tags=tags,
            credential_data=credential_data,
        )
        return await self._request_model(
            "PATCH",
            f"/credentials/{_path_segment(credential_id, 'credential_id')}",
            CredentialModel,
            json=body,
        )

    async def delete_credential(self, credential_id: str) -> None:
        """Delete the specified credential and all of its sightings.

        Requires the `DELETE_CREDENTIAL` permission.

        Raises:
            RestAPIOperationError: 404 `CREDENTIAL_NOT_FOUND_ERROR` if no credential has
                the given ID.
        """
        await self._delete(
            f"/credentials/{_path_segment(credential_id, 'credential_id')}"
        )

    async def get_user(self, user_id: str) -> UserModel:
        """Return the specified live user session.

        Requires the `READ_USER` permission.

        Raises:
            RestAPIOperationError: 404 `USER_NOT_FOUND_ERROR` if no session has that
                ID.
        """
        return await self._request_model(
            "GET", f"/users/{_path_segment(user_id, 'user_id')}", UserModel
        )

    async def get_own_user(self) -> UserModel:
        """Return the current session as a user.

        Requires the `READ_OWN_USER` permission.
        """
        return await self._request_model("GET", "/users/me", UserModel)

    async def get_all_users(
        self,
        user_account_id: str | None = None,
        ids: Collection[str] | None = None,
        id_prefix: str | None = None,
        search: str | None = None,
        sort: UserSort | None = None,
        limit: int | None = None,
        offset: int | None = None,
    ) -> list[UserModel]:
        """List live user sessions.

        Requires the `READ_ALL_USERS` permission. Every filter narrows the result;
        omitted ones do not filter.

        Args:
            user_account_id: Only return sessions of this user account.
            ids: Only return sessions with these IDs, at most 100. IDs that do not exist
                are left out. An empty collection returns an empty list without a
                request.
            id_prefix: Only return sessions whose ID starts with this. Case and hyphens
                do not matter.
            search: Only return sessions whose username or display name contains this
                text, ignoring case.
            sort: `datetime_connected` for the earliest connected first, the default, or
                `username`, or either of them with a leading `-` for descending.
            limit: The most sessions to return, from 1 to 1000. All when `None`.
            offset: How many matching sessions to skip.

        Returns:
            The matching sessions.

        Raises:
            RestAPIOperationError: 422 `UNPROCESSABLE_ENTITY_ERROR` if the server
                rejects a parameter.
        """
        if ids is not None and not ids:
            return []
        return await self._request_model(
            "GET",
            "/users",
            _USER_LIST,
            params=_without_none(
                user_account_id=user_account_id,
                id=None if ids is None else list(ids),
                id_prefix=id_prefix,
                search=search,
                sort=sort,
                limit=limit,
                offset=offset,
            ),
        )

    async def update_own_user(self, display_name: str) -> UserModel:
        """Set the display name of the current session.

        Requires the `UPDATE_OWN_USER` permission.

        Args:
            display_name: The new display name. It belongs to the session, not the
                user account, and is lost on logout.

        Raises:
            RestAPIOperationError: 404 `USER_NOT_FOUND_ERROR` if the session no
                longer exists.
        """
        return await self._request_model(
            "PATCH",
            "/users/me",
            UserModel,
            json={"display_name": display_name},
        )

    async def update_user(
        self,
        user_id: str,
        display_name: str,
    ) -> UserModel:
        """Set the display name of the specified live user session.

        Requires the `UPDATE_USER` permission.

        Args:
            display_name: The new display name for that session.

        Raises:
            RestAPIOperationError: 404 `USER_NOT_FOUND_ERROR` if no session has that
                ID.
        """
        return await self._request_model(
            "PATCH",
            f"/users/{_path_segment(user_id, 'user_id')}",
            UserModel,
            json={"display_name": display_name},
        )

    async def get_all_user_accounts(
        self,
        role_id: str | None = None,
        ids: Collection[str] | None = None,
        id_prefix: str | None = None,
        search: str | None = None,
        sort: UserAccountSort | None = None,
        limit: int | None = None,
        offset: int | None = None,
    ) -> list[UserAccountModel]:
        """List user accounts on the server.

        Requires the `READ_ALL_USER_ACCOUNTS` permission.

        Args:
            role_id: Only return accounts with this role.
            ids: Only return accounts with these IDs, at most 100. IDs that do not exist
                are left out. An empty collection returns an empty list without a
                request.
            id_prefix: Only return accounts whose ID starts with this. Case and hyphens
                do not matter.
            search: Only return accounts whose username contains this text, ignoring
                case.
            sort: `username`, the default, or `-username` for descending.
            limit: The most accounts to return, from 1 to 1000. All when `None`.
            offset: How many matching accounts to skip.

        Raises:
            RestAPIOperationError: 422 `UNPROCESSABLE_ENTITY_ERROR` if the server
                rejects a parameter.
        """
        if ids is not None and not ids:
            return []
        return await self._request_model(
            "GET",
            "/user-accounts",
            _USER_ACCOUNT_LIST,
            params=_without_none(
                role_id=role_id,
                id=None if ids is None else list(ids),
                id_prefix=id_prefix,
                search=search,
                sort=sort,
                limit=limit,
                offset=offset,
            ),
        )

    async def get_own_user_account(self) -> UserAccountModel:
        """Return the user account the current session was logged in with.

        Requires the `READ_OWN_USER_ACCOUNT` permission.

        Raises:
            RestAPIOperationError: 404 `USER_ACCOUNT_NOT_FOUND_ERROR` if the session
                has no user account or the account has been deleted.
        """
        return await self._request_model("GET", "/user-accounts/me", UserAccountModel)

    async def get_user_account(self, user_account_id: str) -> UserAccountModel:
        """Return the specified user account.

        Requires the `READ_USER_ACCOUNT` permission.

        Raises:
            RestAPIOperationError: 404 `USER_ACCOUNT_NOT_FOUND_ERROR` if no user
                account has that ID.
        """
        return await self._request_model(
            "GET",
            f"/user-accounts/{_path_segment(user_account_id, 'user_account_id')}",
            UserAccountModel,
        )

    async def create_user_account(
        self,
        username: str,
        password: str,
        role_id: str,
    ) -> UserAccountModel:
        """Create a user account that can log in with the given credentials and role.

        Requires the `CREATE_USER_ACCOUNT` permission.

        Args:
            username: Must be non-empty and not already used by another account.
            password: Must be non-empty and at most 1024 characters.
            role_id: ID of the role the account holds.

        Returns:
            The created account.

        Raises:
            RestAPIOperationError: 409 `USER_ACCOUNT_USERNAME_ALREADY_EXISTS_ERROR`
                if the username is taken.
            RestAPIOperationError: 422 `INVALID_USER_ACCOUNT_USERNAME_ERROR` if the
                username is not valid.
            RestAPIOperationError: 422 `EMPTY_USER_ACCOUNT_PASSWORD_ERROR` if the
                password is empty.
            RestAPIOperationError: 422 `UNPROCESSABLE_ENTITY_ERROR` if the password
                exceeds 1024 characters.
            RestAPIOperationError: 422 `INVALID_USER_ACCOUNT_ROLE_ERROR` if no role
                has `role_id`.
        """
        return await self._request_model(
            "POST",
            "/user-accounts",
            UserAccountModel,
            json={
                "username": username,
                "password": password,
                "role_id": role_id,
            },
        )

    async def update_own_user_account(
        self,
        username: str | None = None,
        old_password: str | None = None,
        new_password: str | None = None,
    ) -> UserAccountModel:
        """Update the username or password of the account the current session uses.

        Requires the `UPDATE_OWN_USER_ACCOUNT` permission. Changing the password
        logs out the account's other sessions; this one stays logged in.

        Args:
            username: New username. Omit to keep the current one.
            old_password: The account's current password. Must be given together
                with `new_password`.
            new_password: The new password. Must be given together with
                `old_password`.

        Returns:
            The updated account.

        Raises:
            ValueError: If only one of `old_password` and `new_password` is given.
            RestAPIOperationError: 403 `USER_ACCOUNT_AUTHENTICATION_ERROR` if
                `old_password` is wrong.
            RestAPIOperationError: 404 `USER_ACCOUNT_NOT_FOUND_ERROR` if the session
                has no user account or the account has been deleted.
            RestAPIOperationError: 409 `USER_ACCOUNT_USERNAME_ALREADY_EXISTS_ERROR`
                if the username is taken.
            RestAPIOperationError: 422 `INVALID_USER_ACCOUNT_USERNAME_ERROR` if the
                username is not valid.
            RestAPIOperationError: 422 `EMPTY_USER_ACCOUNT_PASSWORD_ERROR` if the
                new password is empty.
            RestAPIOperationError: 422 `UNPROCESSABLE_ENTITY_ERROR` if either
                password exceeds 1024 characters.
        """
        if (old_password is None) != (new_password is None):
            raise ValueError(
                "Both old_password and new_password must be provided together."
            )
        payload: dict[str, JsonValue] = {}
        if username is not None:
            payload["username"] = username
        if old_password is not None and new_password is not None:
            payload["password"] = {
                "old_password": old_password,
                "new_password": new_password,
            }
        return await self._request_model(
            "PATCH", "/user-accounts/me", UserAccountModel, json=payload
        )

    async def update_user_account(
        self,
        user_account_id: str,
        username: str | None = None,
        password: str | None = None,
        role_id: str | None = None,
    ) -> UserAccountModel:
        """Update the specified user account's username, password or role.

        Requires the `UPDATE_USER_ACCOUNT` permission. Changing
        the role logs out all of the account's sessions. Changing the password logs
        out all of them except the caller's own.

        Args:
            username: New username. Omit to keep the current one.
            password: New password, set without needing the old one. Omit to keep
                the current one.
            role_id: ID of the new role. Omit to keep the current one.

        Returns:
            The updated account.

        Raises:
            RestAPIOperationError: 404 `USER_ACCOUNT_NOT_FOUND_ERROR` if no user
                account has that ID.
            RestAPIOperationError: 409 `USER_ACCOUNT_USERNAME_ALREADY_EXISTS_ERROR`
                if the username is taken.
            RestAPIOperationError: 422 `INVALID_USER_ACCOUNT_USERNAME_ERROR` if the
                username is not valid.
            RestAPIOperationError: 422 `EMPTY_USER_ACCOUNT_PASSWORD_ERROR` if the
                password is empty.
            RestAPIOperationError: 422 `UNPROCESSABLE_ENTITY_ERROR` if the password
                exceeds 1024 characters.
            RestAPIOperationError: 422 `INVALID_USER_ACCOUNT_ROLE_ERROR` if no role
                has `role_id`.
        """
        return await self._request_model(
            "PATCH",
            f"/user-accounts/{_path_segment(user_account_id, 'user_account_id')}",
            UserAccountModel,
            json=_without_none(username=username, password=password, role_id=role_id),
        )

    async def delete_user_account(self, user_account_id: str) -> None:
        """Delete the specified user account.

        Requires the `DELETE_USER_ACCOUNT` permission.

        Raises:
            RestAPIOperationError: 404 `USER_ACCOUNT_NOT_FOUND_ERROR` if no user
                account has that ID.
        """
        await self._delete(
            f"/user-accounts/{_path_segment(user_account_id, 'user_account_id')}"
        )

    async def get_all_roles(
        self,
        ids: Collection[str] | None = None,
        id_prefix: str | None = None,
        search: str | None = None,
        sort: RoleSort | None = None,
        limit: int | None = None,
        offset: int | None = None,
    ) -> list[RoleModel]:
        """List roles and the permissions they grant.

        Requires the `READ_ALL_ROLES` permission.

        Args:
            ids: Only return roles with these IDs, at most 100. IDs that do not exist
                are left out. An empty collection returns an empty list without a
                request.
            id_prefix: Only return roles whose ID starts with this. Case and hyphens do
                not matter.
            search: Only return roles whose name or description contains this text,
                ignoring case.
            sort: `name`, the default, or `-name` for descending.
            limit: The most roles to return, from 1 to 1000. All when `None`.
            offset: How many matching roles to skip.

        Returns:
            The matching roles.

        Raises:
            RestAPIOperationError: 422 `UNPROCESSABLE_ENTITY_ERROR` if the server
                rejects a parameter.
        """
        if ids is not None and not ids:
            return []
        return await self._request_model(
            "GET",
            "/roles",
            _ROLE_LIST,
            params=_without_none(
                id=None if ids is None else list(ids),
                id_prefix=id_prefix,
                search=search,
                sort=sort,
                limit=limit,
                offset=offset,
            ),
        )

    async def create_role(
        self,
        name: str,
        description: str,
        permissions: list[str],
    ) -> RoleModel:
        """Create a role that grants the given permissions.

        Requires the `CREATE_ROLE` permission.

        Args:
            name: Must be non-empty and not already used by another role.
            description: Free-text description of the role.
            permissions: Permissions the role grants, as `UserPermissions` values.

        Returns:
            The created role.

        Raises:
            RestAPIOperationError: 409 `ROLE_NAME_ALREADY_EXISTS_ERROR` if the name
                is taken.
            RestAPIOperationError: 422 `EMPTY_ROLE_NAME_ERROR` if the name is empty
                or only whitespace.
        """
        return await self._request_model(
            "POST",
            "/roles",
            RoleModel,
            json={"name": name, "description": description, "permissions": permissions},
        )

    async def get_role(self, role_id: str) -> RoleModel:
        """Return the specified role.

        Requires the `READ_ROLE` permission.

        Raises:
            RestAPIOperationError: 404 `ROLE_NOT_FOUND_ERROR` if no role has that ID.
        """
        return await self._request_model(
            "GET", f"/roles/{_path_segment(role_id, 'role_id')}", RoleModel
        )

    async def update_role(
        self,
        role_id: str,
        name: str | None = None,
        description: str | None = None,
        permissions: list[str] | None = None,
    ) -> RoleModel:
        """Update the specified role's name, description or permissions.

        Requires the `UPDATE_ROLE` permission. Permission changes apply
        to every session holding the role from its next request.

        Args:
            name: New name. Omit to keep the current one.
            description: New description. Omit to keep the current one.
            permissions: Full replacement list of permissions, as `UserPermissions`
                values. Omit to keep the current ones.

        Returns:
            The updated role.

        Raises:
            RestAPIOperationError: 404 `ROLE_NOT_FOUND_ERROR` if no role has that ID.
            RestAPIOperationError: 409 `ROLE_NAME_ALREADY_EXISTS_ERROR` if the name
                is taken.
            RestAPIOperationError: 422 `EMPTY_ROLE_NAME_ERROR` if the name is empty
                or only whitespace.
        """
        return await self._request_model(
            "PATCH",
            f"/roles/{_path_segment(role_id, 'role_id')}",
            RoleModel,
            json=_without_none(
                name=name, description=description, permissions=permissions
            ),
        )

    async def delete_role(self, role_id: str) -> None:
        """Delete the specified role.

        Requires the `DELETE_ROLE` permission.

        Raises:
            RestAPIOperationError: 404 `ROLE_NOT_FOUND_ERROR` if no role has that ID.
            RestAPIOperationError: 409 `ROLE_IN_USE_ERROR` if user accounts still
                hold the role.
        """
        await self._delete(f"/roles/{_path_segment(role_id, 'role_id')}")

    async def get_all_assets(
        self,
        user_account_id: str | None = None,
        ids: Collection[str] | None = None,
        id_prefix: str | None = None,
        search: str | None = None,
        sort: AssetSort | None = None,
        limit: int | None = None,
        offset: int | None = None,
    ) -> list[AssetModel]:
        """List metadata for assets (files or directories an operator uploaded).

        Requires the `READ_ALL_ASSETS` permission. Every filter narrows the result;
        omitted ones do not filter.

        Args:
            user_account_id: Only return assets recorded as uploaded by this user
                account.
            ids: Only return assets with these IDs, at most 100. IDs that do not exist
                are left out. An empty collection returns an empty list without a
                request.
            id_prefix: Only return assets whose ID starts with this. Case and hyphens do
                not matter.
            search: Only return assets whose name or description contains this text,
                ignoring case.
            sort: `datetime_created` for oldest first, the default, or `name`, or either
                of them with a leading `-` for descending.
            limit: The most assets to return, from 1 to 1000. All when `None`.
            offset: How many matching assets to skip.

        Returns:
            The assets' metadata, without content. Use `download_asset` to fetch
            content.

        Raises:
            RestAPIOperationError: 422 `UNPROCESSABLE_ENTITY_ERROR` if the server
                rejects a parameter.
        """
        if ids is not None and not ids:
            return []
        return await self._request_model(
            "GET",
            "/assets",
            _ASSET_LIST,
            params=_without_none(
                user_account_id=user_account_id,
                id=None if ids is None else list(ids),
                id_prefix=id_prefix,
                search=search,
                sort=sort,
                limit=limit,
                offset=offset,
            ),
        )

    async def get_asset(
        self,
        resource_id: str,
    ) -> AssetModel:
        """Return metadata for the specified asset.

        Requires the `READ_ASSET` permission.

        Raises:
            RestAPIOperationError: 404 `RESOURCE_NOT_FOUND_ERROR` if no asset has the
                given ID.
        """
        return await self._request_model(
            "GET", f"/assets/{_path_segment(resource_id, 'resource_id')}", AssetModel
        )

    async def update_asset(
        self,
        resource_id: str,
        name: str | None = None,
        description: str | None = None,
    ) -> AssetModel:
        """Rename or re-describe the specified asset.

        Requires the `UPDATE_ASSET` permission.

        Args:
            name: New name. Omit to keep the current one.
            description: New description. Omit to keep the current one.

        Returns:
            The asset's updated metadata.

        Raises:
            RestAPIOperationError: 404 `RESOURCE_NOT_FOUND_ERROR` if no asset has the
                given ID.
        """
        return await self._request_model(
            "PATCH",
            f"/assets/{_path_segment(resource_id, 'resource_id')}",
            AssetModel,
            json=_without_none(name=name, description=description),
        )

    async def delete_asset(self, resource_id: str) -> None:
        """Delete the specified asset from the repository.

        Requires the `DELETE_ASSET` permission.

        Raises:
            RestAPIOperationError: 404 `RESOURCE_NOT_FOUND_ERROR` if no asset has the
                given ID.
        """
        await self._delete(f"/assets/{_path_segment(resource_id, 'resource_id')}")

    def download_asset(
        self,
        resource_id: str,
        maximum_chunk_size: int = 1024,
    ) -> AsyncGenerator[bytes]:
        """Stream the content of the specified asset.

        The client checks `resource_id` as a path segment immediately. The HTTP
        request starts on the first iteration, so request and transfer errors
        surface during `async for`. Files stream unchanged and directories
        stream as ZIP archives.

        Requires the `DOWNLOAD_ASSET` permission.

        Args:
            maximum_chunk_size: Maximum number of bytes in each yielded chunk.

        Returns:
            An async generator of the content's bytes.

        Raises:
            RestAPIOperationError: 404 `RESOURCE_NOT_FOUND_ERROR` if no asset has the
                given ID.
            RestAPIOperationError: 500 `UNSYNCED_REPOSITORY_RESOURCE_ERROR` if the
                content no longer exists in the server's repository directory.
        """
        return self._stream_download_response(
            path=f"/assets/{_path_segment(resource_id, 'resource_id')}/download",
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
        """Upload a file, or a directory as an archive, as a new asset.

        The transfer is bounded by socket inactivity (30 s to connect, 600 s without
        data), not total duration, so large uploads on slow links can complete.

        Requires the `UPLOAD_ASSET` permission.

        Args:
            file_object: Binary file object to upload. Its file name, when it has one,
                is sent with the upload.
            is_directory: When `True`, `file_object` is an archive that the server
                unpacks into a directory asset. When `False`, it is stored as a file.
            name: Display name. When empty, the uploaded file's name is used.
            description: Free-text description.
            asset_directory_archive_file_format: Archive format of `file_object` for
                a directory upload. When `None`, it is inferred from the file name's
                extension. Only used when `is_directory` is `True`.

        Returns:
            The new asset's metadata.

        Raises:
            RestAPIOperationError: 415
                `REPOSITORY_DIRECTORY_ARCHIVE_FILE_FORMAT_NOT_SPECIFIED_ERROR` if a
                directory upload has no format and its file name has no extension.
            RestAPIOperationError: 415
                `REPOSITORY_DIRECTORY_FILE_NOT_ARCHIVE_FILE_ERROR` if the format or
                extension is not a supported archive format.
            RestAPIOperationError: 415
                `INVALID_REPOSITORY_DIRECTORY_ARCHIVE_FILE_FORMAT_ERROR` if the archive
                cannot be unpacked, or the server runs on Windows and cannot store the
                names of all its members.
        """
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
            "/assets",
            AssetModel,
            data=form_data,
            timeout=_RESOURCE_TRANSFER_TIMEOUT,
        )

    async def get_all_artifacts(
        self,
        agent_id: str | None = None,
        ids: Collection[str] | None = None,
        id_prefix: str | None = None,
        search: str | None = None,
        sort: ArtifactSort | None = None,
        limit: int | None = None,
        offset: int | None = None,
    ) -> list[ArtifactModel]:
        """List metadata for artifacts (files or directories an agent produced).

        Requires the `READ_ALL_ARTIFACTS` permission. Every filter narrows the result;
        omitted ones do not filter.

        Args:
            agent_id: Only return artifacts recorded as produced by this agent.
            ids: Only return artifacts with these IDs, at most 100. IDs that do not
                exist are left out. An empty collection returns an empty list without a
                request.
            id_prefix: Only return artifacts whose ID starts with this. Case and hyphens
                do not matter.
            search: Only return artifacts whose name or description contains this text,
                ignoring case.
            sort: `datetime_created` for oldest first, the default, or `name`, or either
                of them with a leading `-` for descending.
            limit: The most artifacts to return, from 1 to 1000. All when `None`.
            offset: How many matching artifacts to skip.

        Returns:
            The artifacts' metadata, without content. Use `download_artifact` to fetch
            content.

        Raises:
            RestAPIOperationError: 422 `UNPROCESSABLE_ENTITY_ERROR` if the server
                rejects a parameter.
        """
        if ids is not None and not ids:
            return []
        return await self._request_model(
            "GET",
            "/artifacts",
            _ARTIFACT_LIST,
            params=_without_none(
                agent_id=agent_id,
                id=None if ids is None else list(ids),
                id_prefix=id_prefix,
                search=search,
                sort=sort,
                limit=limit,
                offset=offset,
            ),
        )

    async def get_artifact(
        self,
        resource_id: str,
    ) -> ArtifactModel:
        """Return metadata for the specified artifact.

        Requires the `READ_ARTIFACT` permission.

        Raises:
            RestAPIOperationError: 404 `RESOURCE_NOT_FOUND_ERROR` if no artifact has the
                given ID.
        """
        return await self._request_model(
            "GET",
            f"/artifacts/{_path_segment(resource_id, 'resource_id')}",
            ArtifactModel,
        )

    async def update_artifact(
        self,
        resource_id: str,
        name: str | None = None,
        description: str | None = None,
    ) -> ArtifactModel:
        """Rename or re-describe the specified artifact.

        Requires the `UPDATE_ARTIFACT` permission.

        Args:
            name: New name. Omit to keep the current one.
            description: New description. Omit to keep the current one.

        Returns:
            The artifact's updated metadata.

        Raises:
            RestAPIOperationError: 404 `RESOURCE_NOT_FOUND_ERROR` if no artifact has the
                given ID.
        """
        return await self._request_model(
            "PATCH",
            f"/artifacts/{_path_segment(resource_id, 'resource_id')}",
            ArtifactModel,
            json=_without_none(name=name, description=description),
        )

    async def delete_artifact(self, resource_id: str) -> None:
        """Delete the specified artifact from the repository.

        Requires the `DELETE_ARTIFACT` permission.

        Raises:
            RestAPIOperationError: 404 `RESOURCE_NOT_FOUND_ERROR` if no artifact has the
                given ID.
        """
        await self._delete(f"/artifacts/{_path_segment(resource_id, 'resource_id')}")

    def download_artifact(
        self,
        resource_id: str,
        maximum_chunk_size: int = 1024,
    ) -> AsyncGenerator[bytes]:
        """Stream the content of the specified artifact.

        The client checks `resource_id` as a path segment immediately. The HTTP
        request starts on the first iteration, so request and transfer errors
        surface during `async for`. Files stream unchanged and directories
        stream as ZIP archives.

        Requires the `DOWNLOAD_ARTIFACT` permission.

        Args:
            maximum_chunk_size: Maximum number of bytes in each yielded chunk.

        Returns:
            An async generator of the content's bytes.

        Raises:
            RestAPIOperationError: 404 `RESOURCE_NOT_FOUND_ERROR` if no artifact has the
                given ID.
            RestAPIOperationError: 500 `UNSYNCED_REPOSITORY_RESOURCE_ERROR` if the
                content no longer exists in the server's repository directory.
        """
        return self._stream_download_response(
            path=f"/artifacts/{_path_segment(resource_id, 'resource_id')}/download",
            maximum_chunk_size=maximum_chunk_size,
        )

    async def get_all_payloads(
        self,
        agent_type: str | None = None,
        ids: Collection[str] | None = None,
        id_prefix: str | None = None,
        search: str | None = None,
        sort: PayloadSort | None = None,
        limit: int | None = None,
        offset: int | None = None,
    ) -> list[PayloadModel]:
        """List metadata for payloads (files or directories built from an agent
        template).

        Requires the `READ_ALL_PAYLOADS` permission. Every filter narrows the result;
        omitted ones do not filter.

        Args:
            agent_type: Only return payloads of this agent type.
            ids: Only return payloads with these IDs, at most 100. IDs that do not exist
                are left out. An empty collection returns an empty list without a
                request.
            id_prefix: Only return payloads whose ID starts with this. Case and hyphens
                do not matter.
            search: Only return payloads whose name or description contains this text,
                ignoring case.
            sort: `datetime_created` for oldest first, the default, or `name`, or either
                of them with a leading `-` for descending.
            limit: The most payloads to return, from 1 to 1000. All when `None`.
            offset: How many matching payloads to skip.

        Returns:
            The payloads' metadata, without content. Use `download_payload` to fetch
            content.

        Raises:
            RestAPIOperationError: 422 `UNPROCESSABLE_ENTITY_ERROR` if the server
                rejects a parameter.
        """
        if ids is not None and not ids:
            return []
        return await self._request_model(
            "GET",
            "/payloads",
            _PAYLOAD_LIST,
            params=_without_none(
                agent_type=agent_type,
                id=None if ids is None else list(ids),
                id_prefix=id_prefix,
                search=search,
                sort=sort,
                limit=limit,
                offset=offset,
            ),
        )

    async def get_payload(
        self,
        resource_id: str,
    ) -> PayloadModel:
        """Return metadata for the specified payload.

        Requires the `READ_PAYLOAD` permission.

        Raises:
            RestAPIOperationError: 404 `RESOURCE_NOT_FOUND_ERROR` if no payload has the
                given ID.
        """
        return await self._request_model(
            "GET",
            f"/payloads/{_path_segment(resource_id, 'resource_id')}",
            PayloadModel,
        )

    async def update_payload(
        self,
        resource_id: str,
        name: str | None = None,
        description: str | None = None,
    ) -> PayloadModel:
        """Rename or re-describe the specified payload.

        Requires the `UPDATE_PAYLOAD` permission.

        Args:
            name: New name. Omit to keep the current one.
            description: New description. Omit to keep the current one.

        Returns:
            The payload's updated metadata.

        Raises:
            RestAPIOperationError: 404 `RESOURCE_NOT_FOUND_ERROR` if no payload has the
                given ID.
        """
        return await self._request_model(
            "PATCH",
            f"/payloads/{_path_segment(resource_id, 'resource_id')}",
            PayloadModel,
            json=_without_none(name=name, description=description),
        )

    async def delete_payload(self, resource_id: str) -> None:
        """Delete the specified payload from the repository.

        Requires the `DELETE_PAYLOAD` permission.

        Raises:
            RestAPIOperationError: 404 `RESOURCE_NOT_FOUND_ERROR` if no payload has the
                given ID.
        """
        await self._delete(f"/payloads/{_path_segment(resource_id, 'resource_id')}")

    def download_payload(
        self,
        resource_id: str,
        maximum_chunk_size: int = 1024,
    ) -> AsyncGenerator[bytes]:
        """Stream the content of the specified payload.

        The client checks `resource_id` as a path segment immediately. The HTTP
        request starts on the first iteration, so request and transfer errors
        surface during `async for`. Files stream unchanged and directories
        stream as ZIP archives.

        Requires the `DOWNLOAD_PAYLOAD` permission.

        Args:
            maximum_chunk_size: Maximum number of bytes in each yielded chunk.

        Returns:
            An async generator of the content's bytes.

        Raises:
            RestAPIOperationError: 404 `RESOURCE_NOT_FOUND_ERROR` if no payload has the
                given ID.
            RestAPIOperationError: 500 `UNSYNCED_REPOSITORY_RESOURCE_ERROR` if the
                content no longer exists in the server's repository directory.
        """
        return self._stream_download_response(
            path=f"/payloads/{_path_segment(resource_id, 'resource_id')}/download",
            maximum_chunk_size=maximum_chunk_size,
        )

    async def create_stage(
        self,
        source_type: StageSourceType | str,
        resource_id: str | UUID,
        key: str | None = None,
        name: str | None = None,
        description: str = "",
        allowed_listener_ids: Sequence[str | UUID] | None = None,
        max_downloads: int | None = None,
        enabled: bool = True,
        stage_data: dict[str, JsonValue] | None = None,
    ) -> StageModel:
        """Create a hosted stage backed by a payload or asset.

        Requires the `CREATE_STAGE` permission.

        Args:
            source_type: Whether `resource_id` refers to a `PAYLOAD` or `ASSET`.
            resource_id: UUID of the backing payload or asset.
            key: Optional unique opaque locator for addressing this stage.
            name: Display name. When `None`, the server generates one.
            description: Free-text description.
            allowed_listener_ids: Optional non-empty list of listener IDs permitted to
                serve this stage. When `None`, any staging-enabled listener may serve it.
            max_downloads: Optional positive integer cap before the stage becomes
                `EXHAUSTED`.
            enabled: Whether the stage starts enabled.
            stage_data: Optional free-form JSON metadata.

        Returns:
            The newly created stage's metadata.

        Raises:
            RestAPIOperationError: 404 `RESOURCE_NOT_FOUND_ERROR` or
                `LISTENER_NOT_FOUND_ERROR` if the backing resource or an allowed
                listener does not exist; 409 `DUPLICATE_STAGE_KEY_ERROR` if `key` is
                already in use; 422 if `key`, `max_downloads`, or
                `allowed_listener_ids` is invalid.
        """
        body: dict[str, Any] = {
            "source_type": str(StageSourceType(source_type)),
            "resource_id": str(resource_id),
            "key": key,
            "name": name,
            "description": description,
            "allowed_listener_ids": (
                [str(listener_id) for listener_id in allowed_listener_ids]
                if allowed_listener_ids is not None
                else None
            ),
            "max_downloads": max_downloads,
            "enabled": enabled,
            "stage_data": stage_data,
        }
        return await self._request_model("POST", "/stages", StageModel, json=body)

    async def get_all_stages(
        self,
        resource_id: str | None = None,
        enabled: bool | None = None,
        ids: Collection[str] | None = None,
        id_prefix: str | None = None,
        search: str | None = None,
        sort: StageSort | None = None,
        limit: int | None = None,
        offset: int | None = None,
    ) -> list[StageModel]:
        """List hosted stages.

        Requires the `READ_ALL_STAGES` permission. Every filter narrows the result;
        omitted ones do not filter.

        Args:
            resource_id: Only return stages of this payload or asset.
            enabled: Only return enabled stages when `True`, only disabled ones when
                `False`.
            ids: Only return stages with these IDs, at most 100. IDs that do not exist
                are left out. An empty collection returns an empty list without a request.
            id_prefix: Only return stages whose ID starts with this. Case and hyphens do
                not matter.
            search: Only return stages whose name, description or key contains this
                text, ignoring case.
            sort: `datetime_created` for oldest first, the default, or `name`, or either of
                them with a leading `-` for descending.
            limit: The most stages to return, from 1 to 1000. All when `None`.
            offset: How many matching stages to skip.

        Returns:
            The matching stages.

        Raises:
            RestAPIOperationError: 422 `UNPROCESSABLE_ENTITY_ERROR` if the server
                rejects a parameter.
        """
        if ids is not None and not ids:
            return []
        return await self._request_model(
            "GET",
            "/stages",
            _STAGE_LIST,
            params=_without_none(
                resource_id=resource_id,
                # A query value cannot be a bool.
                enabled=None if enabled is None else str(enabled).lower(),
                id=None if ids is None else list(ids),
                id_prefix=id_prefix,
                search=search,
                sort=sort,
                limit=limit,
                offset=offset,
            ),
        )

    async def get_stage(self, stage_id: str | UUID) -> StageModel:
        """Return metadata for the specified stage.

        Requires the `READ_STAGE` permission.

        Raises:
            RestAPIOperationError: 404 `STAGE_NOT_FOUND_ERROR` if no stage has the
                given ID.
        """
        return await self._request_model(
            "GET",
            f"/stages/{_path_segment(stage_id, 'stage_id')}",
            StageModel,
        )

    async def update_stage(
        self,
        stage_id: str | UUID,
        name: str | None = None,
        description: str | None = None,
        key: str | None | _UNSET = _UNSET,
        allowed_listener_ids: Sequence[str | UUID] | None | _UNSET = _UNSET,
        max_downloads: int | None | _UNSET = _UNSET,
        enabled: bool | None = None,
        reset_download_count: bool = False,
        stage_data: dict[str, JsonValue] | None = None,
    ) -> StageModel:
        """Update a stage's configuration.

        For nullable fields (`key`, `allowed_listener_ids`, `max_downloads`), omitting
        the argument keeps the current value while passing `None` clears it.

        Requires the `UPDATE_STAGE` permission.

        Raises:
            RestAPIOperationError: 404 `STAGE_NOT_FOUND_ERROR` or
                `LISTENER_NOT_FOUND_ERROR`; 409 `DUPLICATE_STAGE_KEY_ERROR`; 422 on
                invalid field values.
        """
        body = _without_none(
            name=name,
            description=description,
            enabled=enabled,
            stage_data=stage_data,
        )
        if key is not _UNSET:
            body["key"] = key
        if allowed_listener_ids is not _UNSET:
            body["allowed_listener_ids"] = (
                [str(listener_id) for listener_id in allowed_listener_ids]
                if allowed_listener_ids is not None
                else None
            )
        if max_downloads is not _UNSET:
            body["max_downloads"] = max_downloads
        if reset_download_count:
            body["reset_download_count"] = True

        return await self._request_model(
            "PATCH",
            f"/stages/{_path_segment(stage_id, 'stage_id')}",
            StageModel,
            json=body,
        )

    async def delete_stage(self, stage_id: str | UUID) -> None:
        """Delete the specified hosted stage.

        Requires the `DELETE_STAGE` permission.

        Raises:
            RestAPIOperationError: 404 `STAGE_NOT_FOUND_ERROR` if no stage has the
                given ID.
        """
        await self._delete(path=f"/stages/{_path_segment(stage_id, 'stage_id')}")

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
            # The server's API does not redirect, and following one could send the
            # password to another host.
            async with self._session.request(
                method, url, allow_redirects=False, **kwargs
            ) as response:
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
        except aiohttp.ClientSSLError as exc:
            raise RestAPITLSError(method=method, url=url, reason=str(exc)) from exc
        # The last two are about a host name or port that cannot exist.
        except (aiohttp.ClientError, TimeoutError, UnicodeError, OverflowError) as exc:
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
