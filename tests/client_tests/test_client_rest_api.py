import asyncio
from unittest.mock import Mock

import aiohttp
import pytest

from consortium.api.exceptions import (
    InvalidRestAPICredentialsError,
    InvalidServerRestAPILoginResponseError,
    RestAPIAuthenticationError,
    RestAPIConnectionError,
    RestAPINotLoggedInError,
    RestAPIOperationError,
    RestAPIProtocolError,
)
from consortium.api.models.repository_models import AssetModel
from consortium.api.models.role_models import RoleModel
from consortium.api.models.user_account_models import UserAccountModel
from consortium.api.models.user_models import UserModel
from consortium.api.rest import RestAPI
from tests.client_tests.wire_payloads import wire_payload

pytestmark = pytest.mark.anyio

# The REST API client against the in-memory server: how it classifies every kind of
# server answer and transport failure, and what it sends for each endpoint.

_BASE_URL = "http://localhost:9999/api"
# Each operation: the route it uses and how to run it on a logged-in client.
_OPERATIONS = {
    "login": ("POST", "/login"),
    "request": ("GET", "/assets"),
    "download": ("GET", "/assets/asset/download"),
}


def _rest_api() -> RestAPI:
    return RestAPI(
        username="operator",
        password="operator-password",
        remote_host="localhost",
        remote_port=9999,
    )


@pytest.fixture
async def api(fake_server):
    rest_api = _rest_api()
    yield rest_api
    await rest_api.disconnect()


async def _perform(api: RestAPI, operation: str) -> None:
    if operation == "login":
        await api.connect()
        return
    await api.connect()
    if operation == "request":
        await api.get_all_assets()
    else:
        async for _chunk in api.download_asset("asset"):
            pass


def _break(fake_server, operation: str, status: int, body) -> None:
    method, path = _OPERATIONS[operation]
    fake_server.respond(method, path, status, body)


@pytest.mark.parametrize(
    "body",
    [
        None,
        [],
        "text",
        {},
        {"token_type": "bearer"},
        {"token_type": "bearer", "access_token": None},
        {"token_type": "bearer", "access_token": ""},
        {"token_type": "bearer", "access_token": 42},
        {"token_type": "other", "access_token": "token"},
    ],
)
async def test_invalid_login_responses_are_protocol_errors(api, fake_server, body):
    fake_server.respond("POST", "/login", 200, body)

    with pytest.raises(InvalidServerRestAPILoginResponseError) as raised:
        await api.connect()

    assert isinstance(raised.value, RestAPIProtocolError)
    assert not isinstance(raised.value, RestAPIAuthenticationError)
    assert not api.logged_in
    assert api.json_web_token is None
    (http_session,) = fake_server.http_sessions
    assert http_session.closed
    assert http_session.headers == {}


async def test_a_valid_login_authenticates_later_requests(api, fake_server):
    await api.connect()
    await api.get_all_assets()

    assert api.logged_in
    assert fake_server.calls("GET", "/assets", user="operator") == 1


async def test_a_rejected_login_is_a_credentials_error(api, fake_server):
    fake_server.respond("POST", "/login", 401)

    with pytest.raises(InvalidRestAPICredentialsError):
        await api.connect()


@pytest.mark.parametrize(
    ("method_name", "args", "is_stream"),
    [
        ("get_all_assets", (), False),
        ("get_asset", ("asset",), False),
        ("download_asset", ("asset",), True),
        ("download_artifact", ("artifact",), True),
        ("download_payload", ("payload",), True),
    ],
)
async def test_authenticated_endpoints_refuse_before_login_without_a_request(
    api, fake_server, method_name, args, is_stream
):
    with pytest.raises(RestAPINotLoggedInError):
        if is_stream:
            async for _chunk in getattr(api, method_name)(*args):
                pass
        else:
            await getattr(api, method_name)(*args)

    assert fake_server.requests == []


@pytest.mark.parametrize("operation", list(_OPERATIONS))
@pytest.mark.parametrize(
    "body",
    [
        None,
        [],
        "text",
        {},
        {"error": "upstream unavailable"},
        {"error": []},
        {"error": {}},
        {"error": {"code": []}},
        {"error": {"code": "UPSTREAM", "message": 42}},
    ],
)
async def test_error_responses_without_the_error_envelope_keep_status_and_body(
    api, fake_server, operation, body
):
    _break(fake_server, operation, 503, body)

    with pytest.raises(RestAPIOperationError) as raised:
        await _perform(api, operation)

    assert raised.value.status_code == 503
    assert raised.value.code == "UNEXPECTED_ERROR_RESPONSE"
    assert raised.value.detail == {"response_body": body}


@pytest.mark.parametrize("detail", [None, {"reason": "busy"}, ["one"], "busy"])
async def test_server_errors_keep_their_code_message_and_detail(
    api, fake_server, detail
):
    fake_server.fail("GET", "/assets", 409, "CONFLICT", "Try later", detail)

    with pytest.raises(RestAPIOperationError) as raised:
        await _perform(api, "request")

    assert (raised.value.status_code, raised.value.code, raised.value.message) == (
        409,
        "CONFLICT",
        "Try later",
    )
    assert raised.value.detail == detail


@pytest.mark.parametrize("operation", ["request", "download"])
async def test_an_expired_session_is_a_401_operation_error(api, fake_server, operation):
    # The client ignores a 401's body, so a server envelope does not change it.
    _break(fake_server, operation, 401, {"error": {"code": "X", "message": "Y"}})

    with pytest.raises(RestAPIOperationError) as raised:
        await _perform(api, operation)

    assert raised.value.status_code == 401
    assert raised.value.code == "UNAUTHORIZED_ERROR"


def _expected_error(operation: str, status: int) -> type[Exception]:
    if status >= 400:
        return RestAPIOperationError
    if operation == "login":
        return InvalidServerRestAPILoginResponseError
    return RestAPIProtocolError


@pytest.mark.parametrize(
    ("operation", "status"),
    [
        ("login", 200),
        ("request", 200),
        ("login", 502),
        ("request", 502),
        ("download", 502),
    ],
)
@pytest.mark.parametrize("invalid_body", ["json", "content_type", "encoding"])
async def test_undecodable_bodies_are_classified_by_status(
    api, fake_server, operation, status, invalid_body
):
    cause = {
        "json": ValueError("invalid JSON"),
        "content_type": aiohttp.ContentTypeError(Mock(), ()),
        "encoding": UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid"),
    }[invalid_body]
    _break(fake_server, operation, status, cause)

    with pytest.raises(_expected_error(operation, status)) as raised:
        await _perform(api, operation)

    if status >= 400:
        # An error status stays an operation error even when its body is unreadable.
        assert raised.value.status_code == status
    else:
        assert raised.value.__cause__ is cause
        _, path = _OPERATIONS[operation]
        assert f"{_BASE_URL}{path}" in str(raised.value)


async def test_a_redirect_is_a_protocol_error(api, fake_server):
    fake_server.respond("GET", "/assets", 302, {})

    with pytest.raises(RestAPIProtocolError):
        await _perform(api, "request")


@pytest.mark.parametrize("action", ["start", "stop", "cancel"])
async def test_accepted_generator_lifecycle_requests_return_none(
    api, fake_server, action
):
    # The server accepts these with 202 Accepted rather than 200 or 204.
    fake_server.respond("POST", f"/agent-generators/generator/{action}", 202)
    await api.connect()

    method = getattr(api, f"{action}_agent_generator")

    assert await method("generator") is None
    assert fake_server.calls("POST", f"/agent-generators/generator/{action}") == 1


async def test_downloads_yield_the_resource_bytes(api, fake_server):
    async def chunks():
        yield b"first"
        yield b"second"

    fake_server.respond("GET", "/assets/asset/download", 200, chunks)
    await api.connect()

    assert [chunk async for chunk in api.download_asset("asset")] == [
        b"first",
        b"second",
    ]


@pytest.mark.parametrize(
    ("method_name", "arguments"),
    [
        ("logout_user", ["user-1"]),
        ("logout_user_account", ["ua-1"]),
        ("delete_task", ["task"]),
        ("delete_listener", ["listener"]),
        ("delete_user_account", ["ua-1"]),
    ],
)
async def test_no_content_responses_return_none(api, method_name, arguments):
    await api.connect()

    assert await getattr(api, method_name)(*arguments) is None


@pytest.mark.parametrize("operation", list(_OPERATIONS))
@pytest.mark.parametrize("phase", ["request", "body"])
@pytest.mark.parametrize(
    "cause_type",
    [aiohttp.ClientConnectionError, aiohttp.ClientPayloadError, TimeoutError],
)
async def test_transport_failures_are_connection_errors_keeping_their_cause(
    api, fake_server, operation, phase, cause_type
):
    cause = cause_type("connection lost")
    method, path = _OPERATIONS[operation]
    if phase == "request":
        fake_server.refuse(method, path, cause)
    elif operation == "download":

        async def chunks():
            yield b"partial"
            raise cause

        fake_server.respond(method, path, 200, chunks)
    else:
        fake_server.respond(method, path, 200, cause)

    with pytest.raises(RestAPIConnectionError) as raised:
        await _perform(api, operation)

    assert raised.value.__cause__ is cause
    assert not isinstance(raised.value, RestAPIAuthenticationError)
    assert f"{method} {_BASE_URL}{path}" in str(raised.value)
    if operation == "login":
        # A login that never completed leaves no HTTP session open.
        assert all(http_session.closed for http_session in fake_server.http_sessions)


@pytest.mark.parametrize("operation", list(_OPERATIONS))
@pytest.mark.parametrize("phase", ["request", "body"])
async def test_cancellation_is_not_wrapped(api, fake_server, operation, phase):
    cancelled = asyncio.CancelledError()
    method, path = _OPERATIONS[operation]
    if phase == "request":
        fake_server.refuse(method, path, cancelled)
    elif operation == "download":

        async def chunks():
            yield b"partial"
            raise cancelled

        fake_server.respond(method, path, 200, chunks)
    else:
        fake_server.respond(method, path, 200, cancelled)

    with pytest.raises(asyncio.CancelledError) as raised:
        await _perform(api, operation)

    assert raised.value is cancelled


# What the client sends for user, account and role management.
# The model each account and role route answers with, for routes the fake server does not
# already answer with one.
_RESPONSE_MODELS = {
    ("PATCH", "/users/u1"): UserModel,
    ("GET", "/user-accounts/me"): UserAccountModel,
    ("GET", "/user-accounts/ua1"): UserAccountModel,
    ("POST", "/user-accounts"): UserAccountModel,
    ("PATCH", "/user-accounts/me"): UserAccountModel,
    ("PATCH", "/user-accounts/ua1"): UserAccountModel,
    ("GET", "/roles/admin-role-id"): RoleModel,
    ("POST", "/roles"): RoleModel,
    ("PATCH", "/roles/role1"): RoleModel,
}


@pytest.mark.parametrize(
    ("call", "method", "path", "body"),
    [
        (
            lambda api: api.update_own_user("Alice"),
            "PATCH",
            "/users/me",
            {"display_name": "Alice"},
        ),
        (
            lambda api: api.update_user("u1", "Bob"),
            "PATCH",
            "/users/u1",
            {"display_name": "Bob"},
        ),
        (lambda api: api.get_all_user_accounts(), "GET", "/user-accounts", None),
        (lambda api: api.get_own_user_account(), "GET", "/user-accounts/me", None),
        (
            lambda api: api.get_user_account("ua1"),
            "GET",
            "/user-accounts/ua1",
            None,
        ),
        (
            lambda api: api.create_user_account(
                username="alice", password="pw", role_id="operator-role-id"
            ),
            "POST",
            "/user-accounts",
            {"username": "alice", "password": "pw", "role_id": "operator-role-id"},
        ),
        (
            lambda api: api.update_own_user_account(
                username="alice2",
                old_password="old",
                new_password="new",
            ),
            "PATCH",
            "/user-accounts/me",
            {
                "username": "alice2",
                "password": {"old_password": "old", "new_password": "new"},
            },
        ),
        (
            lambda api: api.update_user_account(
                "ua1", username="alice3", role_id="admin-role-id"
            ),
            "PATCH",
            "/user-accounts/ua1",
            {"username": "alice3", "role_id": "admin-role-id"},
        ),
        (lambda api: api.get_all_roles(), "GET", "/roles", None),
        (
            lambda api: api.get_role("admin-role-id"),
            "GET",
            "/roles/admin-role-id",
            None,
        ),
        (
            lambda api: api.create_role(
                name="AUDITOR",
                description="Reads agents.",
                permissions=["READ_ALL_AGENTS"],
            ),
            "POST",
            "/roles",
            {
                "name": "AUDITOR",
                "description": "Reads agents.",
                "permissions": ["READ_ALL_AGENTS"],
            },
        ),
        (
            lambda api: api.update_role("role1", name="AUDIT", permissions=[]),
            "PATCH",
            "/roles/role1",
            {"name": "AUDIT", "permissions": []},
        ),
        (
            lambda api: api.delete_role("role1"),
            "DELETE",
            "/roles/role1",
            None,
        ),
    ],
)
async def test_account_and_role_requests_reach_the_server_as_sent(
    api, fake_server, call, method, path, body
):
    response_model = _RESPONSE_MODELS.get((method, path))
    if response_model is not None:
        fake_server.respond(method, path, body=wire_payload(response_model))
    await api.connect()

    await call(api)

    (sent,) = fake_server.bodies(method, path)
    assert sent.get("json") == body


@pytest.mark.parametrize(
    ("method", "path", "filters", "expected_params"),
    [
        ("get_all_agent_generators", "/agent-generators", {}, {}),
        (
            "get_all_agent_generators",
            "/agent-generators",
            {
                "agent_type": "mock",
                "status": "RUNNING",
                "ids": ("x-1", "x-2"),
                "id_prefix": "3fa8",
                "search": "dc01",
                "sort": "-name",
                "limit": 5,
                "offset": 0,
            },
            {
                "agent_type": "mock",
                "status": "RUNNING",
                "id": ["x-1", "x-2"],
                "id_prefix": "3fa8",
                "search": "dc01",
                "sort": "-name",
                "limit": 5,
                "offset": 0,
            },
        ),
        ("get_all_listeners", "/listeners", {}, {}),
        (
            "get_all_listeners",
            "/listeners",
            {
                "listener_type": "tcp",
                "status": "RUNNING",
                "ids": ("x-1", "x-2"),
                "id_prefix": "3fa8",
                "search": "dc01",
                "sort": "-name",
                "limit": 5,
                "offset": 0,
            },
            {
                "listener_type": "tcp",
                "status": "RUNNING",
                "id": ["x-1", "x-2"],
                "id_prefix": "3fa8",
                "search": "dc01",
                "sort": "-name",
                "limit": 5,
                "offset": 0,
            },
        ),
        ("get_all_agent_templates", "/agent-templates", {}, {}),
        (
            "get_all_agent_templates",
            "/agent-templates",
            {
                "agent_type": "mock",
                "ids": ("x-1", "x-2"),
                "id_prefix": "3fa8",
                "search": "dc01",
                "sort": "-name",
                "limit": 5,
                "offset": 0,
            },
            {
                "agent_type": "mock",
                "id": ["x-1", "x-2"],
                "id_prefix": "3fa8",
                "search": "dc01",
                "sort": "-name",
                "limit": 5,
                "offset": 0,
            },
        ),
        ("get_all_listener_templates", "/listener-templates", {}, {}),
        (
            "get_all_listener_templates",
            "/listener-templates",
            {
                "listener_type": "tcp",
                "ids": ("x-1", "x-2"),
                "id_prefix": "3fa8",
                "search": "dc01",
                "sort": "-label",
                "limit": 5,
                "offset": 0,
            },
            {
                "listener_type": "tcp",
                "id": ["x-1", "x-2"],
                "id_prefix": "3fa8",
                "search": "dc01",
                "sort": "-label",
                "limit": 5,
                "offset": 0,
            },
        ),
        ("get_all_assets", "/assets", {}, {}),
        (
            "get_all_assets",
            "/assets",
            {
                "user_account_id": "ua-1",
                "ids": ("x-1", "x-2"),
                "id_prefix": "3fa8",
                "search": "dc01",
                "sort": "-name",
                "limit": 5,
                "offset": 0,
            },
            {
                "user_account_id": "ua-1",
                "id": ["x-1", "x-2"],
                "id_prefix": "3fa8",
                "search": "dc01",
                "sort": "-name",
                "limit": 5,
                "offset": 0,
            },
        ),
        ("get_all_artifacts", "/artifacts", {}, {}),
        (
            "get_all_artifacts",
            "/artifacts",
            {
                "agent_id": "a-1",
                "ids": ("x-1", "x-2"),
                "id_prefix": "3fa8",
                "search": "dc01",
                "sort": "name",
                "limit": 5,
                "offset": 0,
            },
            {
                "agent_id": "a-1",
                "id": ["x-1", "x-2"],
                "id_prefix": "3fa8",
                "search": "dc01",
                "sort": "name",
                "limit": 5,
                "offset": 0,
            },
        ),
        ("get_all_payloads", "/payloads", {}, {}),
        (
            "get_all_payloads",
            "/payloads",
            {
                "agent_type": "mock",
                "ids": ("x-1", "x-2"),
                "id_prefix": "3fa8",
                "search": "dc01",
                "sort": "-datetime_created",
                "limit": 5,
                "offset": 0,
            },
            {
                "agent_type": "mock",
                "id": ["x-1", "x-2"],
                "id_prefix": "3fa8",
                "search": "dc01",
                "sort": "-datetime_created",
                "limit": 5,
                "offset": 0,
            },
        ),
        ("get_all_users", "/users", {}, {}),
        (
            "get_all_users",
            "/users",
            {
                "user_account_id": "ua-1",
                "ids": ("x-1", "x-2"),
                "id_prefix": "3fa8",
                "search": "dc01",
                "sort": "username",
                "limit": 5,
                "offset": 0,
            },
            {
                "user_account_id": "ua-1",
                "id": ["x-1", "x-2"],
                "id_prefix": "3fa8",
                "search": "dc01",
                "sort": "username",
                "limit": 5,
                "offset": 0,
            },
        ),
        ("get_all_roles", "/roles", {}, {}),
        (
            "get_all_roles",
            "/roles",
            {
                "ids": ("x-1", "x-2"),
                "id_prefix": "3fa8",
                "search": "dc01",
                "sort": "-name",
                "limit": 5,
                "offset": 0,
            },
            {
                "id": ["x-1", "x-2"],
                "id_prefix": "3fa8",
                "search": "dc01",
                "sort": "-name",
                "limit": 5,
                "offset": 0,
            },
        ),
        ("get_all_remote_providers", "/remote-providers", {}, {}),
        (
            "get_all_remote_providers",
            "/remote-providers",
            {
                "ids": ("x-1", "x-2"),
                "id_prefix": "3fa8",
                "search": "dc01",
                "limit": 5,
                "offset": 0,
            },
            {
                "id": ["x-1", "x-2"],
                "id_prefix": "3fa8",
                "search": "dc01",
                "limit": 5,
                "offset": 0,
            },
        ),
        ("get_all_channels", "/ws/channels", {}, {}),
        (
            "get_all_channels",
            "/ws/channels",
            {
                "ids": ("x-1", "x-2"),
                "id_prefix": "3fa8",
                "search": "dc01",
                "limit": 5,
                "offset": 0,
            },
            {
                "id": ["x-1", "x-2"],
                "id_prefix": "3fa8",
                "search": "dc01",
                "limit": 5,
                "offset": 0,
            },
        ),
        ("get_all_agents", "/agents", {}, {}),
        (
            "get_all_agents",
            "/agents",
            {
                "agent_type": "mock",
                "status": "ACTIVE",
                "listener_id": "l-1",
                "ids": ("a-1", "a-2"),
                "id_prefix": "3fa8",
                "search": "dc01",
                "sort": "-name",
                "limit": 5,
                "offset": 0,
            },
            {
                "agent_type": "mock",
                "status": "ACTIVE",
                "listener_id": "l-1",
                "id": ["a-1", "a-2"],
                "id_prefix": "3fa8",
                "search": "dc01",
                "sort": "-name",
                "limit": 5,
                "offset": 0,
            },
        ),
        ("get_all_stages", "/stages", {}, {}),
        # A query value cannot be a bool.
        ("get_all_stages", "/stages", {"enabled": False}, {"enabled": "false"}),
        (
            "get_all_stages",
            "/stages",
            {
                "resource_id": "r-1",
                "enabled": True,
                "ids": ["s-1"],
                "id_prefix": "3fa8",
                "search": "up",
                "sort": "name",
                "limit": 5,
                "offset": 10,
            },
            {
                "resource_id": "r-1",
                "enabled": "true",
                "id": ["s-1"],
                "id_prefix": "3fa8",
                "search": "up",
                "sort": "name",
                "limit": 5,
                "offset": 10,
            },
        ),
        ("get_all_tasks", "/tasks", {}, {}),
        ("get_all_tasks", "/tasks", {"agent_id": "a-1"}, {"agent_id": "a-1"}),
        ("get_all_tasks", "/tasks", {"status": "QUEUED"}, {"status": "QUEUED"}),
        (
            "get_all_tasks",
            "/tasks",
            {
                "agent_id": "a-1",
                "status": "RUNNING",
                "ids": ("t-1", "t-2"),
                "id_prefix": "3fa8",
                "search": "ls",
                "sort": "-datetime_created",
                "limit": 5,
                "offset": 0,
            },
            {
                "agent_id": "a-1",
                "status": "RUNNING",
                "id": ["t-1", "t-2"],
                "id_prefix": "3fa8",
                "search": "ls",
                "sort": "-datetime_created",
                "limit": 5,
                "offset": 0,
            },
        ),
        ("get_all_user_accounts", "/user-accounts", {}, {}),
        (
            "get_all_user_accounts",
            "/user-accounts",
            {
                "role_id": "r-1",
                "ids": ["ua-1", "ua-2"],
                "id_prefix": "3fa8",
                "search": "bo",
                "sort": "-username",
                "limit": 5,
                "offset": 10,
            },
            {
                "role_id": "r-1",
                "id": ["ua-1", "ua-2"],
                "id_prefix": "3fa8",
                "search": "bo",
                "sort": "-username",
                "limit": 5,
                "offset": 10,
            },
        ),
        ("get_all_credentials", "/credentials", {}, {}),
        (
            "get_all_credentials",
            "/credentials",
            {
                "realm": "CORP",
                "username": "admin",
                "secret_type": "PASSWORD",
                "status": "VALID",
                "tag": "prod",
                "secret_hash": "ab12",
                "agent_id": "a-1",
                "artifact_id": "ar-1",
                "ids": ["c-1", "c-2"],
                "id_prefix": "3fa8",
                "search": "dc01",
                "sort": "-datetime_last_seen",
                "limit": 5,
                "offset": 0,
            },
            {
                "realm": "CORP",
                "username": "admin",
                "secret_type": "PASSWORD",
                "status": "VALID",
                "tag": "prod",
                "secret_hash": "ab12",
                "agent_id": "a-1",
                "artifact_id": "ar-1",
                "id": ["c-1", "c-2"],
                "id_prefix": "3fa8",
                "search": "dc01",
                "sort": "-datetime_last_seen",
                "limit": 5,
                "offset": 0,
            },
        ),
    ],
)
async def test_list_parameters_are_sent_as_query_parameters(
    api, fake_server, method, path, filters, expected_params
):
    await api.connect()

    assert await getattr(api, method)(**filters) == []

    (sent,) = fake_server.bodies("GET", path)
    assert sent.get("params") == expected_params


# A URL cannot say "no IDs", and the server would answer such a request with everything.
@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("get_all_agent_generators", "/agent-generators"),
        ("get_all_listeners", "/listeners"),
        ("get_all_agent_templates", "/agent-templates"),
        ("get_all_listener_templates", "/listener-templates"),
        ("get_all_assets", "/assets"),
        ("get_all_artifacts", "/artifacts"),
        ("get_all_payloads", "/payloads"),
        ("get_all_users", "/users"),
        ("get_all_roles", "/roles"),
        ("get_all_remote_providers", "/remote-providers"),
        ("get_all_channels", "/ws/channels"),
        ("get_all_agents", "/agents"),
        ("get_all_stages", "/stages"),
        ("get_all_tasks", "/tasks"),
        ("get_all_user_accounts", "/user-accounts"),
        ("get_all_credentials", "/credentials"),
    ],
)
async def test_an_empty_collection_of_ids_sends_no_request(
    api, fake_server, method, path
):
    await api.connect()

    assert await getattr(api, method)(ids=set()) == []

    assert fake_server.calls("GET", path) == 0


async def test_changing_a_password_needs_both_old_and_new(api, fake_server):
    await api.connect()

    with pytest.raises(ValueError, match="old_password and new_password"):
        await api.update_own_user_account(old_password="old")

    assert fake_server.calls("PATCH", "/user-accounts/me") == 0


async def test_responses_are_returned_as_their_models(api, fake_server):
    asset = wire_payload(AssetModel, name="asset")
    fake_server.respond("GET", "/assets", body=[asset])
    await api.connect()

    assert await api.get_all_assets() == [AssetModel.model_validate(asset)]


@pytest.mark.schema_mismatch
async def test_a_response_that_does_not_match_its_model_is_a_protocol_error(
    api, fake_server
):
    fake_server.respond("GET", "/assets", body=[{"resource_id": "not-a-uuid"}])
    await api.connect()

    with pytest.raises(RestAPIProtocolError):
        await api.get_all_assets()


@pytest.mark.parametrize(
    ("remote_host", "remote_port"), [("::1", 9999), ("127.0.0.1", 99999), ("a..b", 80)]
)
async def test_an_address_that_cannot_exist_is_a_connection_error(
    remote_host, remote_port
):
    rest_api = RestAPI(
        username="user",
        password="secret",
        remote_host=remote_host,
        remote_port=remote_port,
    )
    with pytest.raises(RestAPIConnectionError):
        await rest_api.connect()


async def test_a_server_that_does_not_speak_http_is_a_connection_error():
    async def answer(_reader, writer):
        writer.write(b"SSH-2.0-OpenSSH_9.6\r\n")
        await writer.drain()
        writer.close()

    async with await asyncio.start_server(answer, "127.0.0.1", 0) as server:
        rest_api = RestAPI(
            username="user",
            password="secret",
            remote_host="127.0.0.1",
            remote_port=server.sockets[0].getsockname()[1],
        )
        with pytest.raises(RestAPIConnectionError):
            await rest_api.connect()
