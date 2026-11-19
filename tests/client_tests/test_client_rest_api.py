import asyncio
from unittest.mock import AsyncMock, MagicMock, Mock

import aiohttp
import pytest

from consortium.client.client_rest_api import RestAPI
from consortium.client.exceptions.rest_api_exceptions import (
    InvalidRestAPICredentialsError,
    InvalidServerRestAPILoginResponseError,
    RestAPIAuthenticationError,
    RestAPIConnectionError,
    RestAPIOperationError,
    RestAPIProtocolError,
)

pytestmark = pytest.mark.anyio
URL = "http://localhost:9999/api/assets/all"


@pytest.fixture(scope="session")
def anyio_backend():
    return "asyncio"


@pytest.fixture
def transport(monkeypatch):
    response = MagicMock(spec=aiohttp.ClientResponse)
    response.status = 200
    response.reason = "OK"
    response.content_length = None
    response.json = AsyncMock(return_value={})
    response.__aenter__.return_value = response
    session = Mock()
    session.headers = {}
    session.close = AsyncMock()
    session.request.return_value = response
    monkeypatch.setattr(aiohttp, "ClientSession", Mock(return_value=session))
    api = RestAPI("user", "password", "localhost", 9999)
    return api, session, response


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
    assert isinstance(raised.value, RestAPIAuthenticationError)
    assert raised.value.status_code == 200
    assert not api.logged_in
    assert api.json_web_token is None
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
    api, _, response = transport
    response.status = 503
    response.json.return_value = body

    with pytest.raises(RestAPIOperationError) as raised:
        await _perform(api, operation)

    assert raised.value.status_code == 503
    assert raised.value.code == "UNEXPECTED_ERROR_RESPONSE"
    assert raised.value.detail == {"response_body": body}


@pytest.mark.parametrize("detail", [None, {"reason": "busy"}, ["one"], "busy"])
async def test_server_error_details_are_preserved(transport, detail):
    api, _, response = transport
    response.status = 409
    response.json.return_value = {
        "error": {"code": "CONFLICT", "message": "Try later", "detail": detail}
    }

    with pytest.raises(RestAPIOperationError) as raised:
        await _perform(api, "request")

    assert raised.value.code == "CONFLICT"
    assert raised.value.message == "Try later"
    assert raised.value.detail == detail


async def test_error_detail_is_optional(transport):
    api, _, response = transport
    response.status = 500
    response.json.return_value = {"error": {"code": "FAILED", "message": "Failed"}}

    with pytest.raises(RestAPIOperationError) as raised:
        await _perform(api, "request")

    assert raised.value.detail is None


@pytest.mark.parametrize("operation", ["request", "download"])
async def test_expired_sessions_keep_the_401_recovery_contract(transport, operation):
    api, _, response = transport
    response.status = 401

    with pytest.raises(RestAPIOperationError) as raised:
        await _perform(api, operation)

    assert raised.value.status_code == 401
    assert raised.value.code == "UNAUTHORIZED_ERROR"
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
    transport, operation, status, invalid_body
):
    api, _, response = transport
    response.status = status
    cause = {
        "json": ValueError("invalid JSON"),
        "content_type": aiohttp.ContentTypeError(Mock(), ()),
        "encoding": UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid"),
    }[invalid_body]
    response.json.side_effect = cause

    error_type = RestAPIOperationError if status >= 400 else RestAPIProtocolError
    with pytest.raises(error_type) as raised:
        await _perform(api, operation)

    assert raised.value.status_code == status
    if status == 200:
        error = raised.value
        if operation == "login":
            error = error.__cause__
        assert error.__cause__ is cause
        assert URL.rsplit("/", 2)[0] in str(error)


@pytest.mark.parametrize("body", [None, True, 42, "text", []])
async def test_successful_object_requests_reject_wrong_shapes(transport, body):
    api, _, response = transport
    response.json.return_value = body

    with pytest.raises(RestAPIProtocolError) as raised:
        await api.get_asset_by_resource_id("asset")

    assert raised.value.status_code == 200
    assert raised.value.url.endswith("/assets/asset")


async def test_collection_and_individual_agent_response_contracts(transport):
    api, _, response = transport
    api.logged_in = True
    response.json.return_value = []
    assert await api.get_all_agents() == []
    response.json.return_value = {"agent_id": "agent"}
    assert await api.get_agent_by_agent_id("agent") == {"agent_id": "agent"}
    with pytest.raises(RestAPIProtocolError):
        await api.get_all_agents()
    response.json.return_value = [None]
    with pytest.raises(RestAPIProtocolError):
        await api.get_all_agents()


async def test_downloads_yield_resource_bytes_without_json_decoding(transport):
    api, _, response = transport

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


@pytest.mark.parametrize("method", ["logout", "delete_task_by_task_id"])
async def test_only_declared_empty_responses_are_accepted(transport, method):
    api, _, response = transport
    api.logged_in = True
    response.status = 204
    response.json.return_value = None
    arguments = [] if method == "logout" else ["task"]

    assert await getattr(api, method)(*arguments) is None
    response.json.assert_not_awaited()
    with pytest.raises(RestAPIProtocolError):
        await api.get_all_assets()


@pytest.mark.parametrize("operation", ["login", "request", "download"])
@pytest.mark.parametrize("phase", ["request", "body"])
@pytest.mark.parametrize(
    "cause_type",
    [aiohttp.ClientConnectionError, aiohttp.ClientPayloadError, TimeoutError],
)
async def test_transport_failures_keep_their_cause(
    transport, operation, phase, cause_type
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
        await _perform(api, operation)

    assert raised.value.__cause__ is cause
    assert not isinstance(raised.value, RestAPIAuthenticationError)
    assert raised.value.method == ("POST" if operation == "login" else "GET")
    assert "/api/" in raised.value.url
    assert raised.value.status_code == (200 if phase == "body" else None)
    if operation == "login":
        session.close.assert_awaited_once()


@pytest.mark.parametrize("operation", ["login", "request", "download"])
@pytest.mark.parametrize("phase", ["request", "body"])
async def test_cancellation_is_not_wrapped(transport, operation, phase):
    api, _, response = transport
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
        await _perform(api, operation)

    assert raised.value is cancelled


async def _perform(api, operation):
    if operation == "login":
        await api.connect()
    elif operation == "request":
        await api._make_api_request("GET", URL)
    else:
        async for _chunk in api.download_asset_by_resource_id("asset"):
            pass
