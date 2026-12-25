import httpx2
import pytest

from consortium.api.models.user_models import JSONWebTokenModel
from tests.api_tests.utils import validate_response

pytestmark = pytest.mark.anyio


@pytest.mark.parametrize("username", ["admin", "operator", "spectator"])
async def test_every_role_can_log_in(app, username):
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app), base_url="http://test"
    ) as client:
        validate_response(
            test_response=await client.post(
                "/api/login", data={"username": username, "password": username}
            ),
            expected_model=JSONWebTokenModel,
            expected_status_code=200,
        )
        await client.post("/api/logout")


# A failed login says nothing, so a wrong password and an unknown user look the same.
@pytest.mark.parametrize(
    ("username", "password"),
    [("admin", "wrong-password"), ("does-not-exist", "somepassword")],
)
async def test_failed_login_returns_an_empty_401(app, username, password):
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.post(
            "/api/login", data={"username": username, "password": password}
        )
    assert response.status_code == 401
    assert not response.content


async def test_login_while_already_logged_in_returns_new_jwt(admin_client):
    """A second login attempt while already logged in issues a fresh JWT (idempotent login)."""
    old_token = admin_client.headers["Authorization"]
    response = await admin_client.post(
        "/api/login",
        data={"username": "admin", "password": "admin"},
    )
    validate_response(
        test_response=response,
        expected_model=JSONWebTokenModel,
        expected_status_code=200,
    )
    new_token = f"Bearer {response.json()['access_token']}"
    assert new_token != old_token, "Expected a new JWT to be issued on re-login"
    # Restore original token so session-scoped client is unaffected by this test.
    admin_client.headers["Authorization"] = old_token


async def test_login_with_malformed_multipart_returns_400_authenticated_and_401_unauthenticated(
    app, admin_client
):
    """POST /api/login declares 400 and returns 400 when authenticated, bare 401 otherwise."""
    responses = app.openapi()["paths"]["/api/login"]["post"]["responses"]
    assert "400" in responses

    validate_response(
        test_response=await admin_client.post(
            "/api/login",
            headers={"Content-Type": "multipart/form-data"},
            content=b"not-a-valid-multipart-body",
        ),
        expected_error_code="BAD_REQUEST_ERROR",
        expected_status_code=400,
    )

    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.post(
            "/api/login",
            headers={"Content-Type": "multipart/form-data"},
            content=b"not-a-valid-multipart-body",
        )
        assert response.status_code == 401
        assert not response.content


@pytest.mark.parametrize("scheme", ["Bearer", "bearer", "BEARER"])
async def test_authorization_scheme_is_case_insensitive(admin_client, scheme):
    token = admin_client.headers["Authorization"].removeprefix("Bearer ")
    response = await admin_client.get(
        "/api/users/me", headers={"Authorization": f"{scheme} {token}"}
    )
    assert response.status_code == 200, response.text


# A form can name its own encoding, and UTF-7 can encode half of a surrogate pair, which
# the database cannot. Any answer but an empty 401 would tell what server this is.
async def test_a_username_that_utf_8_cannot_encode_returns_an_empty_401(app):
    fields = {"username": "+2AA-", "password": "x"}
    parts = "".join(
        f'--b\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'
        for name, value in fields.items()
    )
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.post(
            "/api/login",
            content=f"{parts}--b--\r\n",
            headers={"Content-Type": "multipart/form-data; boundary=b; charset=utf-7"},
        )
    assert response.status_code == 401
    assert not response.content
