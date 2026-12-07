import asyncio
from http import HTTPStatus
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock

import aiohttp
import pytest
from loguru import logger
from pydantic import SecretStr

import consortium.client.client_rest_api as rest_api_module
from consortium.client.client_rest_api import RestAPI
from consortium.client.exceptions.rest_api_exceptions import (
    InvalidRestAPICredentialsError,
    InvalidServerRestAPILoginResponseError,
    RestAPIAuthenticationError,
    RestAPIConnectionError,
    RestAPINotLoggedInError,
    RestAPIOperationError,
    RestAPIProtocolError,
)

pytestmark = pytest.mark.anyio
PATH = "/assets/all"


@pytest.fixture(scope="session")
def anyio_backend():
    return "asyncio"


@pytest.fixture
def request_logs():
    records = []
    sink_id = logger.add(lambda message: records.append(message.record), level="DEBUG")
    try:
        yield records
    finally:
        logger.remove(sink_id)


@pytest.fixture
def request_clock(monkeypatch):
    clock = Mock(return_value=10.0)
    monkeypatch.setattr(rest_api_module, "time", SimpleNamespace(perf_counter=clock))
    return clock


@pytest.fixture
def transport(monkeypatch):
    response = MagicMock(spec=aiohttp.ClientResponse)
    response.status = 200
    response.reason = "OK"
    response.content_length = None
    response.json = AsyncMock(return_value={})
    response.__aenter__.return_value = response
    session = Mock(closed=False)
    session.headers = {}

    async def close():
        session.closed = True

    session.close = AsyncMock(side_effect=close)
    session.request.return_value = response
    session_factory = Mock(return_value=session)
    monkeypatch.setattr(aiohttp, "ClientSession", session_factory)
    api = RestAPI(
        username="user",
        password=SecretStr("password"),
        remote_host="localhost",
        remote_port=9999,
    )
    session_factory.assert_not_called()
    return api, session, response


def _authenticate(api: RestAPI, session: Mock) -> None:
    api.logged_in = True
    api.json_web_token = "token"
    api._session = session


def test_login_response_error_has_no_diamond_inheritance():
    assert issubclass(InvalidServerRestAPILoginResponseError, RestAPIProtocolError)
    assert not issubclass(
        InvalidServerRestAPILoginResponseError, RestAPIAuthenticationError
    )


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
async def test_invalid_login_shapes_are_protocol_errors(transport, body):
    api, session, response = transport
    response.json.return_value = body

    with pytest.raises(InvalidServerRestAPILoginResponseError) as raised:
        await api.connect()

    assert isinstance(raised.value, RestAPIProtocolError)
    assert not isinstance(raised.value, RestAPIAuthenticationError)
    assert "HTTP 200:" in str(raised.value)
    assert not api.logged_in
    assert api.json_web_token is None
    assert api._session is None
    assert session.headers == {}


async def test_login_validates_tokens_before_authenticating(transport):
    api, session, response = transport
    response.json.return_value = {"token_type": "bearer", "access_token": "token"}

    await api.connect()

    assert api.logged_in
    assert api.json_web_token == "token"
    assert session.headers == {"Authorization": "Bearer token"}


async def test_login_401_remains_a_credentials_error(transport):
    api, _, response = transport
    response.status = 401

    with pytest.raises(InvalidRestAPICredentialsError):
        await api.connect()

    response.json.assert_not_awaited()


@pytest.mark.parametrize(
    ("method_name", "args", "is_stream"),
    [
        ("get_all_assets", (), False),
        ("get_asset_by_resource_id", ("asset",), False),
        ("download_asset_by_resource_id", ("asset",), True),
        ("download_artifact_by_resource_id", ("artifact",), True),
        ("download_payload_by_resource_id", ("payload",), True),
    ],
)
async def test_all_authenticated_endpoints_require_login(
    transport, method_name, args, is_stream
):
    api, session, _ = transport

    with pytest.raises(RestAPINotLoggedInError):
        if is_stream:
            async for _chunk in getattr(api, method_name)(*args):
                pass
        else:
            await getattr(api, method_name)(*args)

    session.request.assert_not_called()


@pytest.mark.parametrize("operation", ["login", "request", "download"])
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
async def test_malformed_http_errors_preserve_status(transport, operation, body):
    api, session, response = transport
    response.status = 503
    response.json.return_value = body

    with pytest.raises(RestAPIOperationError) as raised:
        await _perform(api, session, operation)

    assert raised.value.status_code == 503
    assert "HTTP 503 (UNEXPECTED_ERROR_RESPONSE):" in str(raised.value)
    assert raised.value.detail == {"response_body": body}


@pytest.mark.parametrize("detail", [None, {"reason": "busy"}, ["one"], "busy"])
async def test_server_error_details_are_preserved(transport, detail):
    api, session, response = transport
    response.status = 409
    response.json.return_value = {
        "error": {"code": "CONFLICT", "message": "Try later", "detail": detail}
    }

    with pytest.raises(RestAPIOperationError) as raised:
        await _perform(api, session, "request")

    assert raised.value.status_code == 409
    assert str(raised.value) == (
        "Failed to make REST API request. HTTP 409 (CONFLICT): Try later"
    )
    assert raised.value.detail == detail


async def test_error_detail_is_optional(transport):
    api, session, response = transport
    response.status = 500
    response.json.return_value = {"error": {"code": "FAILED", "message": "Failed"}}

    with pytest.raises(RestAPIOperationError) as raised:
        await _perform(api, session, "request")

    assert raised.value.detail is None


@pytest.mark.parametrize("operation", ["request", "download"])
async def test_expired_sessions_keep_the_401_recovery_contract(transport, operation):
    api, session, response = transport
    response.status = 401

    with pytest.raises(RestAPIOperationError) as raised:
        await _perform(api, session, operation)

    assert raised.value.status_code == 401
    assert "HTTP 401 (UNAUTHORIZED_ERROR):" in str(raised.value)
    response.json.assert_not_awaited()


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
async def test_decoding_failures_are_classified_at_the_boundary(
    transport, request_logs, operation, status, invalid_body
):
    api, session, response = transport
    response.status = status
    cause = {
        "json": ValueError("invalid JSON"),
        "content_type": aiohttp.ContentTypeError(Mock(), ()),
        "encoding": UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid"),
    }[invalid_body]
    response.json.side_effect = cause

    if status >= 400:
        error_type = RestAPIOperationError
    elif operation == "login":
        error_type = InvalidServerRestAPILoginResponseError
    else:
        error_type = RestAPIProtocolError

    with pytest.raises(error_type) as raised:
        await _perform(api=api, session=session, operation=operation)

    if status >= 400:
        assert raised.value.status_code == status
    else:
        assert raised.value.__cause__ is cause
        assert "http://localhost:9999/api/" in str(raised.value)
        assert f"HTTP {status}:" in str(raised.value)

    assert len(request_logs) == 1
    assert f" {status} " in request_logs[0]["message"]


@pytest.mark.parametrize(
    "method_name",
    [
        "start_agent_generator_by_agent_generator_id",
        "stop_agent_generator_by_agent_generator_id",
        "cancel_agent_generator_by_agent_generator_id",
    ],
)
async def test_generator_lifecycle_202_null_responses_succeed(transport, method_name):
    api, session, response = transport
    _authenticate(api, session)
    response.status = 202
    response.json.return_value = None

    assert await getattr(api, method_name)("generator") is None


async def test_downloads_yield_resource_bytes_without_json_decoding(transport):
    api, session, response = transport
    _authenticate(api, session)

    async def chunks(size):
        assert size == 1024
        yield b"first"
        yield b"second"

    response.content.iter_chunked = chunks

    assert [chunk async for chunk in api.download_asset_by_resource_id("asset")] == [
        b"first",
        b"second",
    ]
    response.json.assert_not_awaited()


@pytest.mark.parametrize(
    ("method", "arguments"),
    [
        ("logout", []),
        ("logout_user_by_user_id", ["user-1"]),
        ("logout_user_account_by_user_account_id", ["ua-1"]),
        ("delete_task_by_task_id", ["task"]),
        ("delete_listener_by_listener_id", ["listener"]),
        ("delete_user_account_by_user_account_id", ["ua-1"]),
    ],
)
async def test_204_empty_responses_return_none_without_json_decoding(
    transport, method, arguments
):
    api, session, response = transport
    _authenticate(api, session)
    response.status = 204
    response.json.return_value = None

    assert await getattr(api, method)(*arguments) is None
    response.json.assert_not_awaited()


@pytest.mark.parametrize("operation", ["login", "request", "download"])
@pytest.mark.parametrize("phase", ["request", "body"])
@pytest.mark.parametrize(
    "cause_type",
    [aiohttp.ClientConnectionError, aiohttp.ClientPayloadError, TimeoutError],
)
async def test_transport_failures_keep_their_cause(
    transport, request_logs, operation, phase, cause_type
):
    api, session, response = transport
    cause = cause_type("connection lost")
    if phase == "request":
        response.__aenter__.side_effect = cause
    elif operation == "download":

        async def chunks(_size):
            yield b"partial"
            raise cause

        response.content.iter_chunked = chunks
    else:
        response.json.side_effect = cause

    with pytest.raises(RestAPIConnectionError) as raised:
        await _perform(api=api, session=session, operation=operation)

    expected_method = "POST" if operation == "login" else "GET"
    expected_path = {
        "login": "/login",
        "request": PATH,
        "download": "/assets/download/asset",
    }[operation]
    assert raised.value.__cause__ is cause
    assert not isinstance(raised.value, RestAPIAuthenticationError)
    assert str(raised.value) == (
        "Failed to make REST API request. "
        f"{expected_method} http://localhost:9999/api{expected_path}: "
        "REST API transport failed or timed out."
    )
    if operation == "login":
        session.close.assert_awaited_once()

    assert len(request_logs) == 1
    record = request_logs[0]
    assert record["level"].name == "DEBUG"
    assert (
        f"{expected_method} http://localhost:9999/api{expected_path}"
        in record["message"]
    )
    if phase == "request":
        assert " FAILED " in record["message"]
    else:
        assert " 200 " in record["message"]
    assert record["message"].endswith("ms")


@pytest.mark.parametrize("operation", ["login", "request", "download"])
@pytest.mark.parametrize("phase", ["request", "body"])
async def test_cancellation_is_not_wrapped(transport, request_logs, operation, phase):
    api, session, response = transport
    cancelled = asyncio.CancelledError()
    if phase == "request":
        response.__aenter__.side_effect = cancelled
    elif operation == "download":

        async def chunks(_size):
            yield b"partial"
            raise cancelled

        response.content.iter_chunked = chunks
    else:
        response.json.side_effect = cancelled

    with pytest.raises(asyncio.CancelledError) as raised:
        await _perform(api=api, session=session, operation=operation)

    assert raised.value is cancelled
    assert len(request_logs) == 1
    assert request_logs[0]["level"].name == "DEBUG"


@pytest.mark.parametrize(
    ("operation", "status", "error_type"),
    [
        ("login", 200, None),
        ("request", 200, None),
        ("request", 204, None),
        ("download", 200, None),
        ("request", 302, RestAPIProtocolError),
        ("request", 401, RestAPIOperationError),
        ("request", 422, RestAPIOperationError),
        ("request", 503, RestAPIOperationError),
    ],
)
async def test_each_request_logs_once_at_debug(
    transport, request_logs, operation, status, error_type
):
    api, session, response = transport
    response.status = status
    response.reason = HTTPStatus(status).phrase
    response.json.return_value = {"token_type": "bearer", "access_token": "token"}

    async def chunks(_size):
        yield b"payload"

    response.content.iter_chunked = chunks

    if error_type is None:
        await _perform(api=api, session=session, operation=operation)
    else:
        with pytest.raises(error_type):
            await _perform(api=api, session=session, operation=operation)

    assert len(request_logs) == 1
    assert request_logs[0]["level"].name == "DEBUG"
    assert f" {status} {response.reason} " in request_logs[0]["message"]


@pytest.mark.parametrize("status", [200, 503])
async def test_request_duration_includes_json_body_reading(
    transport, request_logs, request_clock, status
):
    api, session, response = transport
    _authenticate(api=api, session=session)
    response.status = status

    async def read_body():
        request_clock.return_value = 12.5
        return {"error": {"code": "FAILED", "message": "Failure"}}

    response.json.side_effect = read_body

    if status == 200:
        await api.get_all_assets()
    else:
        with pytest.raises(RestAPIOperationError):
            await api.get_all_assets()

    assert len(request_logs) == 1
    assert request_logs[0]["message"].endswith("2500.0ms")
    response.__aexit__.assert_awaited_once()


@pytest.mark.parametrize("close_early", [False, True])
async def test_download_logs_total_duration_when_its_stream_exits(
    transport, request_logs, request_clock, close_early
):
    api, session, response = transport
    _authenticate(api=api, session=session)

    async def chunks(_size):
        yield b"first"
        yield b"second"

    response.content.iter_chunked = chunks
    stream = api.download_asset_by_resource_id(resource_id="asset")
    assert await anext(stream) == b"first"
    assert request_logs == []
    request_clock.return_value = 15.0

    if close_early:
        await stream.aclose()
    else:
        assert [chunk async for chunk in stream] == [b"second"]

    assert len(request_logs) == 1
    assert request_logs[0]["message"].endswith("5000.0ms")
    response.__aexit__.assert_awaited_once()


async def test_user_and_user_account_rest_api_requests(transport):
    api, session, response = transport
    _authenticate(api, session)
    response.json.return_value = {"ok": True}

    await api.update_own_user_display_name("Alice")
    session.request.assert_called_with(
        "PATCH",
        "http://localhost:9999/api/users/me",
        json={"display_name": "Alice"},
    )

    await api.update_user_display_name_by_user_id("u1", "Bob")
    session.request.assert_called_with(
        "PATCH",
        "http://localhost:9999/api/users/u1",
        json={"display_name": "Bob"},
    )

    await api.get_all_user_accounts()
    session.request.assert_called_with(
        "GET", "http://localhost:9999/api/user-accounts/all"
    )

    await api.get_own_user_account()
    session.request.assert_called_with(
        "GET", "http://localhost:9999/api/user-accounts/me"
    )

    await api.get_user_account_by_user_account_id("ua1")
    session.request.assert_called_with(
        "GET", "http://localhost:9999/api/user-accounts/ua1"
    )

    response.status = 201
    await api.create_user_account(
        username="alice", password=SecretStr("pw"), role_id="operator-role-id"
    )
    session.request.assert_called_with(
        "POST",
        "http://localhost:9999/api/user-accounts",
        json={"username": "alice", "password": "pw", "role_id": "operator-role-id"},
    )

    response.status = 200
    await api.update_own_user_account(
        username="alice2",
        old_password=SecretStr("old"),
        new_password=SecretStr("new"),
    )
    session.request.assert_called_with(
        "PATCH",
        "http://localhost:9999/api/user-accounts/me",
        json={
            "username": "alice2",
            "password": {"old_password": "old", "new_password": "new"},
        },
    )

    with pytest.raises(ValueError, match="old_password and new_password"):
        await api.update_own_user_account(old_password=SecretStr("old"))

    await api.update_user_account_by_user_account_id(
        "ua1", username="alice3", role_id="admin-role-id"
    )
    session.request.assert_called_with(
        "PATCH",
        "http://localhost:9999/api/user-accounts/ua1",
        json={"username": "alice3", "role_id": "admin-role-id"},
    )

    await api.get_all_roles()
    session.request.assert_called_with("GET", "http://localhost:9999/api/roles/all")

    await api.get_role_by_role_id("admin-role-id")
    session.request.assert_called_with(
        "GET", "http://localhost:9999/api/roles/admin-role-id"
    )

    response.status = 201
    await api.create_role(
        name="AUDITOR", description="Reads agents.", permissions=["READ_ALL_AGENTS"]
    )
    session.request.assert_called_with(
        "POST",
        "http://localhost:9999/api/roles",
        json={
            "name": "AUDITOR",
            "description": "Reads agents.",
            "permissions": ["READ_ALL_AGENTS"],
        },
    )

    response.status = 200
    await api.update_role_by_role_id("role1", name="AUDIT", permissions=[])
    session.request.assert_called_with(
        "PATCH",
        "http://localhost:9999/api/roles/role1",
        json={"name": "AUDIT", "permissions": []},
    )

    response.status = 204
    await api.delete_role_by_role_id("role1")
    session.request.assert_called_with(
        "DELETE", "http://localhost:9999/api/roles/role1"
    )


async def _perform(api: RestAPI, session: Mock, operation: str) -> None:
    if operation == "login":
        await api.connect()
    elif operation == "request":
        _authenticate(api, session)
        await api._make_api_request("GET", PATH)
    else:
        _authenticate(api, session)
        async for _chunk in api.download_asset_by_resource_id("asset"):
            pass
