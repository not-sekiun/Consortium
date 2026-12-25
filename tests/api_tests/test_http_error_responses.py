import json
from enum import StrEnum

import httpx2
import pytest

from tests.api_tests.utils import build_create_request_body, validate_response

pytestmark = pytest.mark.anyio


class _HTTPMethod(StrEnum):
    GET = "GET"
    POST = "POST"
    PUT = "PUT"
    DELETE = "DELETE"
    PATCH = "PATCH"
    OPTIONS = "OPTIONS"


_ALL_METHODS = set(_HTTPMethod)


async def _build_endpoints_map(app) -> dict[str, list[_HTTPMethod]]:
    """Fetch the OpenAPI spec from the running app and build path→methods map."""
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        spec = (await client.get("/openapi.json")).json()

    str_to_method = {
        "get": _HTTPMethod.GET,
        "post": _HTTPMethod.POST,
        "put": _HTTPMethod.PUT,
        "delete": _HTTPMethod.DELETE,
        "patch": _HTTPMethod.PATCH,
        "options": _HTTPMethod.OPTIONS,
    }
    endpoints: dict[str, list[_HTTPMethod]] = {}
    for path, methods_dict in spec["paths"].items():
        for method_str in methods_dict:
            if method_str not in str_to_method:
                continue
            # Replace {param} placeholders with their bare name so
            # 405/401 tests hit the right parameterized route.
            url_path = path.replace("{", "").replace("}", "")
            method_enum = str_to_method[method_str]
            endpoints.setdefault(url_path, []).append(method_enum)
    return endpoints


async def test_unauthorized_error_response(app):
    """Every endpoint returns an empty 401 when no auth header is provided."""
    endpoints = await _build_endpoints_map(app)
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        method_to_fn = {
            _HTTPMethod.GET: client.get,
            _HTTPMethod.POST: client.post,
            _HTTPMethod.PUT: client.put,
            _HTTPMethod.DELETE: client.delete,
            _HTTPMethod.PATCH: client.patch,
            _HTTPMethod.OPTIONS: client.options,
        }
        for endpoint, supported_methods in endpoints.items():
            for method in supported_methods:
                response = await method_to_fn[method](endpoint)
                assert response.status_code == 401, (
                    f"Expected 401 at {method} {endpoint}, "
                    f"got {response.status_code}: {response.text}"
                )
                assert not response.content, (
                    f"Expected empty body on 401 at {method} {endpoint}, "
                    f"got: {response.text}"
                )


async def test_not_found_error_response(admin_client):
    """A request to a path that does not exist returns 404 with standard error body."""
    validate_response(
        test_response=await admin_client.get("/does-not-exist"),
        expected_error_code="NOT_FOUND_ERROR",
        expected_status_code=404,
    )


async def test_method_not_allowed_error_response(app, admin_client):
    """Each endpoint returns 405 with standard body for unsupported HTTP methods."""
    endpoints = await _build_endpoints_map(app)
    method_to_fn = {
        _HTTPMethod.GET: admin_client.get,
        _HTTPMethod.POST: admin_client.post,
        _HTTPMethod.PUT: admin_client.put,
        _HTTPMethod.DELETE: admin_client.delete,
        _HTTPMethod.PATCH: admin_client.patch,
        _HTTPMethod.OPTIONS: admin_client.options,
    }
    for endpoint, supported_methods in endpoints.items():
        for test_method in _ALL_METHODS:
            if test_method in supported_methods:
                continue
            response = await method_to_fn[test_method](endpoint)
            # 404s occur when a test path coincidentally matches a parameterized
            # route (e.g. DELETE /api/user-accounts/all vs DELETE
            # /api/user-accounts/{id}). 422s appear when a body is required.
            # Both are false positives — skip them.
            if response.status_code in (404, 422):
                continue
            assert response.status_code == 405, (
                f"Expected 405 at {test_method} {endpoint}, "
                f"got {response.status_code}: {response.text}"
            )
            validate_response(
                test_response=response,
                expected_error_code="METHOD_NOT_ALLOWED_ERROR",
            )


@pytest.mark.parametrize(
    ("method", "path", "json_body"),
    [
        ("GET", "/api/assets/not-a-uuid", None),
        ("PATCH", "/api/assets/not-a-uuid", {"name": "new-name"}),
        ("DELETE", "/api/assets/not-a-uuid", None),
        ("GET", "/api/assets/download/not-a-uuid", None),
        ("GET", "/api/artifacts/not-a-uuid", None),
        ("PATCH", "/api/artifacts/not-a-uuid", {"name": "new-name"}),
        ("DELETE", "/api/artifacts/not-a-uuid", None),
        ("GET", "/api/artifacts/download/not-a-uuid", None),
        ("GET", "/api/payloads/not-a-uuid", None),
        ("PATCH", "/api/payloads/not-a-uuid", {"name": "new-name"}),
        ("DELETE", "/api/payloads/not-a-uuid", None),
        ("GET", "/api/payloads/download/not-a-uuid", None),
        ("GET", "/api/agents/not-a-uuid", None),
        ("PATCH", "/api/agents/not-a-uuid", {"name": "new-name"}),
        ("POST", "/api/agents/not-a-uuid/tasks", {"command": "shell", "arguments": {}}),
        ("GET", "/api/agent-generators/not-a-uuid", None),
        ("PATCH", "/api/agent-generators/not-a-uuid", {"name": "new-name"}),
        ("DELETE", "/api/agent-generators/not-a-uuid", None),
        ("POST", "/api/agent-generators/not-a-uuid/start", None),
        ("POST", "/api/agent-generators/not-a-uuid/stop", None),
        ("POST", "/api/agent-generators/not-a-uuid/cancel", None),
        ("GET", "/api/remote-providers/not-a-uuid", None),
        ("GET", "/api/listeners/not-a-uuid", None),
        ("DELETE", "/api/listeners/not-a-uuid", None),
        ("POST", "/api/listeners/not-a-uuid/start", None),
        ("POST", "/api/listeners/not-a-uuid/stop", None),
        ("POST", "/api/listeners/not-a-uuid/cancel", None),
        (
            "POST",
            "/api/listener-templates/not-a-uuid",
            build_create_request_body(options={}),
        ),
        ("PATCH", "/api/user-accounts/not-a-uuid", {"username": "newname"}),
        ("DELETE", "/api/user-accounts/not-a-uuid", None),
    ],
)
async def test_routes_reject_invalid_uuid_path_parameters(
    admin_client, method, path, json_body
):
    validate_response(
        test_response=await admin_client.request(method, path, json=json_body),
        expected_error_code="INVALID_UUID_ERROR",
        expected_status_code=422,
    )


_MISSING_UUID = "00000000-0000-4000-8000-000000000099"


@pytest.mark.parametrize(
    ("method", "path", "json_body", "expected_error_code"),
    [
        (
            "GET",
            f"/api/agent-generators/{_MISSING_UUID}",
            None,
            "AGENT_GENERATOR_NOT_FOUND_ERROR",
        ),
        (
            "PATCH",
            f"/api/agent-generators/{_MISSING_UUID}",
            {"name": "new-name"},
            "AGENT_GENERATOR_NOT_FOUND_ERROR",
        ),
        (
            "DELETE",
            f"/api/agent-generators/{_MISSING_UUID}",
            None,
            "AGENT_GENERATOR_NOT_FOUND_ERROR",
        ),
        (
            "POST",
            f"/api/agent-generators/{_MISSING_UUID}/start",
            None,
            "AGENT_GENERATOR_NOT_FOUND_ERROR",
        ),
        (
            "POST",
            f"/api/agent-generators/{_MISSING_UUID}/stop",
            None,
            "AGENT_GENERATOR_NOT_FOUND_ERROR",
        ),
        (
            "POST",
            f"/api/agent-generators/{_MISSING_UUID}/cancel",
            None,
            "AGENT_GENERATOR_NOT_FOUND_ERROR",
        ),
        (
            "GET",
            f"/api/listeners/{_MISSING_UUID}",
            None,
            "LISTENER_NOT_FOUND_ERROR",
        ),
        (
            "PATCH",
            f"/api/listeners/{_MISSING_UUID}",
            {"name": "new-name"},
            "LISTENER_NOT_FOUND_ERROR",
        ),
        (
            "DELETE",
            f"/api/listeners/{_MISSING_UUID}",
            None,
            "LISTENER_NOT_FOUND_ERROR",
        ),
        (
            "POST",
            f"/api/listeners/{_MISSING_UUID}/start",
            None,
            "LISTENER_NOT_FOUND_ERROR",
        ),
        (
            "POST",
            f"/api/listeners/{_MISSING_UUID}/stop",
            None,
            "LISTENER_NOT_FOUND_ERROR",
        ),
        (
            "POST",
            f"/api/listeners/{_MISSING_UUID}/cancel",
            None,
            "LISTENER_NOT_FOUND_ERROR",
        ),
        (
            "POST",
            f"/api/listener-templates/{_MISSING_UUID}",
            build_create_request_body(options={}),
            "LISTENER_TEMPLATE_NOT_FOUND_ERROR",
        ),
        (
            "PATCH",
            f"/api/user-accounts/{_MISSING_UUID}",
            {"username": "newname"},
            "USER_ACCOUNT_NOT_FOUND_ERROR",
        ),
        (
            "DELETE",
            f"/api/user-accounts/{_MISSING_UUID}",
            None,
            "USER_ACCOUNT_NOT_FOUND_ERROR",
        ),
        (
            "POST",
            f"/api/logout/user-account/{_MISSING_UUID}",
            None,
            "USER_ACCOUNT_NOT_FOUND_ERROR",
        ),
        (
            "POST",
            f"/api/logout/user/{_MISSING_UUID}",
            None,
            "USER_NOT_FOUND_ERROR",
        ),
    ],
)
async def test_routes_return_404_for_unknown_uuid(
    admin_client, method, path, json_body, expected_error_code
):
    validate_response(
        test_response=await admin_client.request(method, path, json=json_body),
        expected_error_code=expected_error_code,
        expected_status_code=404,
    )


_LOGIN_LIMIT = 64 * 1024
_BODY_LIMIT = 1024 * 1024


class _Body:
    """A streamed body that records how much of it the server read."""

    def __init__(self, size: int) -> None:
        self._size = size
        self.sent = 0

    async def __aiter__(self):
        while self.sent < self._size:
            chunk = b"a" * min(64 * 1024, self._size - self.sent)
            self.sent += len(chunk)
            yield chunk


# A streamed body is sent chunked unless its size is declared.
@pytest.mark.parametrize("chunked", [False, True])
@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("POST", "/api/agents/unknown/tasks"),
        ("PATCH", "/api/user-accounts/me"),
        # The path of the upload, but the endpoint that updates an asset.
        ("PATCH", "/api/assets/upload"),
    ],
)
async def test_an_oversized_body_is_refused_unread(
    spectator_client, method, path, chunked
):
    body = _Body(size=_BODY_LIMIT + 1)
    response = await spectator_client.request(
        method,
        path,
        content=body,
        headers={} if chunked else {"Content-Length": str(_BODY_LIMIT + 1)},
    )
    validate_response(
        test_response=response,
        expected_error_code="CONTENT_TOO_LARGE_ERROR",
        expected_status_code=413,
    )
    assert body.sent == 0


@pytest.mark.parametrize(
    ("path", "size"),
    [
        ("/api/login", _LOGIN_LIMIT + 1),
        # Says nothing about the limit to somebody who is not logged in.
        ("/api/agents/unknown/tasks", _BODY_LIMIT + 1),
    ],
)
@pytest.mark.parametrize("chunked", [False, True])
async def test_an_oversized_body_without_a_login_gets_an_empty_401(
    app, path, size, chunked
):
    body = _Body(size=size)
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.post(
            path,
            content=body,
            headers={"Content-Type": "application/x-www-form-urlencoded"}
            | ({} if chunked else {"Content-Length": str(size)}),
        )
    assert response.status_code == 401
    assert not response.content
    assert body.sent == 0


async def test_a_body_at_the_limit_is_read(admin_client):
    body = _Body(size=_BODY_LIMIT)
    response = await admin_client.patch(
        "/api/user-accounts/me",
        content=body,
        headers={"Content-Length": str(_BODY_LIMIT)},
    )
    assert response.status_code == 422
    assert body.sent == _BODY_LIMIT


async def test_an_asset_larger_than_the_body_limit_can_be_uploaded(admin_client):
    content = b"a" * (_BODY_LIMIT + 1)
    response = await admin_client.post(
        "/api/assets/upload",
        data={"is_directory": "false"},
        files={"file": ("large.bin", content)},
    )
    assert response.status_code == 200
    asset = response.json()
    assert asset["size"] == len(content)
    await admin_client.delete(f"/api/assets/{asset['resource_id']}")


_ID = "00000000-0000-4000-8000-000000000014"
_HALF_OF_A_PAIR = "\ud800"


# Once stored, no response that contains such text could be sent, so one name would break
# a list for every user.
@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("PATCH", "/api/users/me", {"display_name": _HALF_OF_A_PAIR}),
        ("PATCH", f"/api/agents/{_ID}", {"name": _HALF_OF_A_PAIR}),
        (
            "POST",
            f"/api/agents/{_ID}/tasks",
            {"command": "x", "arguments": {"a": [{_HALF_OF_A_PAIR: 1}]}},
        ),
        (
            "POST",
            f"/api/agent-templates/{_ID}",
            {"options": {"name": _HALF_OF_A_PAIR}},
        ),
        ("PATCH", f"/api/agent-generators/{_ID}", {"description": _HALF_OF_A_PAIR}),
        (
            "POST",
            f"/api/listener-templates/{_ID}",
            {"options": {}, "name": _HALF_OF_A_PAIR},
        ),
        ("PATCH", f"/api/listeners/{_ID}", {"parameters": {"a": _HALF_OF_A_PAIR}}),
        ("PATCH", f"/api/assets/{_ID}", {"name": _HALF_OF_A_PAIR}),
        ("PATCH", f"/api/roles/{_ID}", {"description": _HALF_OF_A_PAIR}),
    ],
)
async def test_text_that_utf_8_cannot_encode_returns_422(
    admin_client, method, path, body
):
    response = await admin_client.request(
        method,
        path,
        content=json.dumps(body),
        headers={"Content-Type": "application/json"},
    )
    validate_response(
        test_response=response,
        expected_error_code="UNPROCESSABLE_ENTITY_ERROR",
        expected_status_code=422,
    )
