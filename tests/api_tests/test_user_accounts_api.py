import contextlib
import json
import uuid
from unittest.mock import AsyncMock

import httpx2
import pytest

from consortium.api.models.user_account_models import UserAccountModel
from consortium.server.exceptions.infrastructure_exceptions.database_exceptions import (
    BaseDatabaseError,
)
from tests.api_tests.conftest import login_as
from tests.api_tests.utils import validate_response

pytestmark = pytest.mark.anyio

# Edits by ID act on a fresh account from the `account` fixture, so the shared admin,
# operator and spectator accounts only change in tests about one's own account, which
# restore them afterwards.


@pytest.fixture
async def account(admin_client, role_ids):
    credentials = {"username": uuid.uuid4().hex, "password": uuid.uuid4().hex}
    response = await admin_client.post(
        "/api/user-accounts", json=credentials | {"role_id": role_ids["OPERATOR"]}
    )
    assert response.status_code == 201, response.text
    created = response.json()
    yield created
    await admin_client.delete(f"/api/user-accounts/{created['user_account_id']}")


# A second, independent session for an existing account, as another login would make.
@contextlib.asynccontextmanager
async def _second_session(app, services, username: str):
    account = await services.user_accounts_service.get_user_account_by_username(
        username=username
    )
    token = services.users_service.create_user(user_account=account).json_web_token
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app),
        base_url="http://test",
        headers={"Authorization": f"Bearer {token.to_json()['access_token']}"},
    ) as client:
        assert (await client.get("/api/users/me")).status_code == 200
        yield client


@pytest.mark.usefixtures("restore_default_user_accounts_after_test")
@pytest.mark.parametrize("role", ["ADMIN", "OPERATOR", "SPECTATOR"])
async def test_admin_creates_accounts_with_any_role(app, admin_client, role_ids, role):
    credentials = {"username": uuid.uuid4().hex, "password": uuid.uuid4().hex}

    created = validate_response(
        test_response=await admin_client.post(
            "/api/user-accounts", json=credentials | {"role_id": role_ids[role]}
        ),
        expected_model=UserAccountModel,
        expected_status_code=201,
    ).json()

    validate_response(
        test_response=await admin_client.get(
            f"/api/user-accounts/{created['user_account_id']}"
        ),
        expected_model=UserAccountModel,
        expected_status_code=200,
        validator_function=lambda r: (
            r.json()["username"] == credentials["username"]
            and "password" not in r.json()
            and r.json()["role"]["name"] == role
        ),
    )
    # The password was accepted and stored, even though it is never returned.
    async with login_as(app, credentials["username"], credentials["password"]):
        pass


@pytest.mark.usefixtures("restore_default_user_accounts_after_test")
async def test_only_admins_manage_other_accounts(
    admin_client, client, account, role_ids
):
    account_path = f"/api/user-accounts/{account['user_account_id']}"
    requests = [
        ("GET", "/api/user-accounts/all", None),
        ("GET", account_path, None),
        (
            "POST",
            "/api/user-accounts",
            {
                "username": uuid.uuid4().hex,
                "password": uuid.uuid4().hex,
                "role_id": role_ids["OPERATOR"],
            },
        ),
        ("PATCH", account_path, {"username": uuid.uuid4().hex}),
        ("DELETE", account_path, None),
    ]

    for method, path, body in requests:
        response = await client.request(method, path, json=body)
        if client is admin_client:
            assert response.status_code < 300, (method, path, response.text)
        else:
            validate_response(
                test_response=response,
                expected_error_code="FORBIDDEN_ERROR",
                expected_status_code=403,
            )


async def test_permission_is_checked_before_the_account_id(admin_client, client):
    response = await client.get("/api/user-accounts/not-a-valid-uuid")

    if client is admin_client:
        validate_response(
            test_response=response,
            expected_error_code="INVALID_UUID_ERROR",
            expected_status_code=422,
        )
    else:
        validate_response(
            test_response=response,
            expected_error_code="FORBIDDEN_ERROR",
            expected_status_code=403,
        )


async def test_every_role_can_read_its_own_account(client):
    validate_response(
        test_response=await client.get("/api/user-accounts/me"),
        expected_model=UserAccountModel,
        expected_status_code=200,
    )


async def test_admin_updates_username_password_and_role(
    app, admin_client, account, role_ids
):
    update = {
        "username": uuid.uuid4().hex,
        "password": uuid.uuid4().hex,
        "role_id": role_ids["SPECTATOR"],
    }
    account_path = f"/api/user-accounts/{account['user_account_id']}"

    validate_response(
        test_response=await admin_client.patch(account_path, json=update),
        expected_model=UserAccountModel,
        expected_status_code=200,
    )
    validate_response(
        test_response=await admin_client.get(account_path),
        expected_model=UserAccountModel,
        expected_status_code=200,
        validator_function=lambda r: (
            r.json()["username"] == update["username"]
            and "password" not in r.json()
            and r.json()["role"]["name"] == "SPECTATOR"
        ),
    )
    # The new password works; the response never carried it.
    async with login_as(app, update["username"], update["password"]):
        pass


@pytest.mark.usefixtures("restore_default_user_accounts_after_test")
async def test_admins_and_operators_update_their_own_account(
    admin_client, operator_client, client
):
    new_username = uuid.uuid4().hex
    own = (await client.get("/api/user-accounts/me")).json()

    response = await client.patch(
        "/api/user-accounts/me",
        json={
            "username": new_username,
            "password": {
                # The test accounts' passwords equal their usernames (see conftest).
                "old_password": own["username"],
                "new_password": uuid.uuid4().hex,
            },
        },
    )

    if client in (admin_client, operator_client):
        validate_response(
            test_response=response,
            expected_model=UserAccountModel,
            expected_status_code=200,
            validator_function=lambda r: r.json()["username"] == new_username,
        )
    else:
        validate_response(
            test_response=response,
            expected_error_code="FORBIDDEN_ERROR",
            expected_status_code=403,
        )


@pytest.mark.usefixtures("restore_default_user_accounts_after_test")
async def test_own_password_change_needs_the_current_password(admin_client):
    validate_response(
        test_response=await admin_client.patch(
            "/api/user-accounts/me",
            json={
                "password": {
                    "old_password": "definitely-wrong-password",
                    "new_password": "newpassword",
                }
            },
        ),
        expected_error_code="USER_ACCOUNT_AUTHENTICATION_ERROR",
        expected_status_code=403,
    )


_UNKNOWN_ROLE_ID = "00000000-0000-4000-8000-0000000000aa"


# Bodies are written for each target: "create" posts a new account, "me" patches the
# admin's own account and "by_id" patches the fresh account by ID. A `None` role ID is
# filled in with the OPERATOR role.
@pytest.mark.parametrize(
    ("target", "body", "status", "error_code"),
    [
        ("create", {"username": ""}, 422, "INVALID_USER_ACCOUNT_USERNAME_ERROR"),
        ("create", {"password": ""}, 422, "EMPTY_USER_ACCOUNT_PASSWORD_ERROR"),
        (
            "create",
            {"username": "admin"},
            409,
            "USER_ACCOUNT_USERNAME_ALREADY_EXISTS_ERROR",
        ),
        (
            "create",
            {"role_id": _UNKNOWN_ROLE_ID},
            422,
            "INVALID_USER_ACCOUNT_ROLE_ERROR",
        ),
        ("me", {"username": ""}, 422, "INVALID_USER_ACCOUNT_USERNAME_ERROR"),
        (
            "me",
            {"password": {"old_password": "admin", "new_password": ""}},
            422,
            "EMPTY_USER_ACCOUNT_PASSWORD_ERROR",
        ),
        (
            "me",
            {"username": "operator"},
            409,
            "USER_ACCOUNT_USERNAME_ALREADY_EXISTS_ERROR",
        ),
        ("by_id", {"username": ""}, 422, "INVALID_USER_ACCOUNT_USERNAME_ERROR"),
        ("by_id", {"password": ""}, 422, "EMPTY_USER_ACCOUNT_PASSWORD_ERROR"),
        (
            "by_id",
            {"username": "operator"},
            409,
            "USER_ACCOUNT_USERNAME_ALREADY_EXISTS_ERROR",
        ),
        (
            "by_id",
            {"username": "renamed", "role_id": _UNKNOWN_ROLE_ID},
            422,
            "INVALID_USER_ACCOUNT_ROLE_ERROR",
        ),
    ],
)
async def test_invalid_account_changes_are_rejected_and_change_nothing(
    admin_client, account, role_ids, target, body, status, error_code
):
    if target == "create":
        method, path = "POST", "/api/user-accounts"
        body = {
            "username": "newuser",
            "password": "somepass",
            "role_id": role_ids["OPERATOR"],
        } | body
    elif target == "me":
        method, path = "PATCH", "/api/user-accounts/me"
    else:
        method, path = "PATCH", f"/api/user-accounts/{account['user_account_id']}"
    before = (await admin_client.get("/api/user-accounts/all")).json()

    validate_response(
        test_response=await admin_client.request(method, path, json=body),
        expected_error_code=error_code,
        expected_status_code=status,
    )

    assert (await admin_client.get("/api/user-accounts/all")).json() == before


async def test_deleted_accounts_are_gone(admin_client, account):
    account_path = f"/api/user-accounts/{account['user_account_id']}"

    validate_response(
        test_response=await admin_client.delete(account_path),
        expected_status_code=204,
    )
    validate_response(
        test_response=await admin_client.get(account_path),
        expected_error_code="USER_ACCOUNT_NOT_FOUND_ERROR",
        expected_status_code=404,
    )


@pytest.mark.usefixtures("restore_default_user_accounts_after_test")
async def test_deleting_your_own_account_ends_your_session(admin_client):
    own_id = (await admin_client.get("/api/user-accounts/me")).json()["user_account_id"]

    validate_response(
        test_response=await admin_client.delete(f"/api/user-accounts/{own_id}"),
        expected_status_code=204,
    )
    validate_response(
        test_response=await admin_client.get("/api/user-accounts/me"),
        expected_status_code=401,
    )


@pytest.mark.usefixtures("restore_default_user_accounts_after_test")
@pytest.mark.parametrize("change", ["password", "role"])
async def test_admin_credential_changes_end_every_session_of_the_account(
    admin_client, operator_client, role_ids, change
):
    operator_id = (await operator_client.get("/api/user-accounts/me")).json()[
        "user_account_id"
    ]
    update = (
        {"password": uuid.uuid4().hex}
        if change == "password"
        else {"role_id": role_ids["SPECTATOR"]}
    )

    response = await admin_client.patch(
        f"/api/user-accounts/{operator_id}", json=update
    )

    assert response.status_code == 200, response.text
    assert (await operator_client.get("/api/users/me")).status_code == 401


@pytest.mark.usefixtures("restore_default_user_accounts_after_test")
@pytest.mark.parametrize(
    ("new_password", "other_sessions_survive"),
    [("new-operator-password", False), ("operator", True)],
)
async def test_own_password_change_keeps_this_session_and_ends_the_others(
    app, services, operator_client, new_password, other_sessions_survive
):
    async with _second_session(app, services, "operator") as other_session:
        response = await operator_client.patch(
            "/api/user-accounts/me",
            json={
                "password": {"old_password": "operator", "new_password": new_password}
            },
        )

        assert response.status_code == 200, response.text
        assert (await operator_client.get("/api/users/me")).status_code == 200
        other_status = (await other_session.get("/api/users/me")).status_code
        assert other_status == (200 if other_sessions_survive else 401)


@pytest.mark.usefixtures("restore_default_user_accounts_after_test")
async def test_own_username_change_keeps_the_session_and_updates_the_user_view(
    operator_client,
):
    new_username = f"operator-{uuid.uuid4().hex[:8]}"

    response = await operator_client.patch(
        "/api/user-accounts/me", json={"username": new_username}
    )

    assert response.status_code == 200, response.text
    me = (await operator_client.get("/api/users/me")).json()
    assert me["username"] == me["user_account"]["username"] == new_username


# The database is replaced by one that fails, which no request can provoke. One read
# route stands for every route that maps the failure to a bare 500, and login shows
# the failure is never told apart from bad credentials.
@pytest.mark.parametrize(
    ("method", "path", "database_method", "kwargs", "expected_status"),
    [
        ("GET", "/api/user-accounts/all", "get_all_user_accounts", {}, 500),
        (
            "POST",
            "/api/login",
            "get_user_account_by_username",
            {"data": {"username": "admin", "password": "admin"}},
            401,
        ),
    ],
)
async def test_database_failures_are_hidden_by_api(
    admin_client,
    services,
    monkeypatch,
    method,
    path,
    database_method,
    kwargs,
    expected_status,
):
    monkeypatch.setattr(
        services.user_accounts_service._user_accounts_database,
        database_method,
        AsyncMock(side_effect=BaseDatabaseError(message="Internal database fault.")),
    )

    response = await admin_client.request(method=method, url=path, **kwargs)

    assert response.status_code == expected_status
    assert "Internal database fault" not in response.text
    if expected_status == 401:
        assert response.content == b""


async def test_no_account_endpoint_returns_a_password(admin_client, account, role_ids):
    account_path = f"/api/user-accounts/{account['user_account_id']}"
    new_account = {
        "username": uuid.uuid4().hex,
        "password": uuid.uuid4().hex,
        "role_id": role_ids["OPERATOR"],
    }
    created = await admin_client.post("/api/user-accounts", json=new_account)
    assert created.status_code == 201, created.text
    responses = [
        await admin_client.get("/api/user-accounts/all"),
        await admin_client.get(account_path),
        await admin_client.get("/api/user-accounts/me"),
        created,
        await admin_client.patch(account_path, json={"password": uuid.uuid4().hex}),
    ]
    await admin_client.delete(f"/api/user-accounts/{created.json()['user_account_id']}")

    for response in responses:
        assert response.status_code < 300, response.text
        body = response.json()
        for entry in body if isinstance(body, list) else [body]:
            assert "password" not in entry
            assert "password_hash" not in entry
        assert new_account["password"] not in response.text
        assert "$argon2" not in response.text


@pytest.mark.usefixtures("restore_default_user_accounts_after_test")
async def test_update_own_account_never_returns_a_password(admin_client):
    response = await admin_client.patch(
        "/api/user-accounts/me",
        json={"password": {"old_password": "admin", "new_password": "admin"}},
    )

    assert response.status_code == 200, response.text
    assert "password" not in response.json()
    assert "$argon2" not in response.text


async def test_overlong_passwords_are_rejected_and_change_nothing(
    admin_client, account, role_ids
):
    too_long = "x" * 1025
    before = (await admin_client.get("/api/user-accounts/all")).json()
    requests = [
        (
            "POST",
            "/api/user-accounts",
            {
                "username": "newuser",
                "password": too_long,
                "role_id": role_ids["OPERATOR"],
            },
        ),
        (
            "PATCH",
            f"/api/user-accounts/{account['user_account_id']}",
            {"password": too_long},
        ),
        (
            "PATCH",
            "/api/user-accounts/me",
            {"password": {"old_password": "admin", "new_password": too_long}},
        ),
    ]

    for method, path, body in requests:
        response = await admin_client.request(method, path, json=body)
        assert response.status_code == 422, (method, path, response.text)
        # The rejected password is never echoed back in the validation errors.
        assert too_long not in response.text, (method, path)

    assert (await admin_client.get("/api/user-accounts/all")).json() == before


async def test_a_password_beside_an_invalid_field_is_not_echoed(admin_client, account):
    # Pydantic's errors carry the value they rejected, which holds the password even when
    # the error is not about it: a missing field rejects the whole object, and a body that
    # is not an object at all (a list, or the object double-encoded as a JSON string) is
    # rejected whole.
    secret = "SUPER_SECRET_PASSWORD"
    own_password = {"old_password": secret, "new_password": secret}
    requests = [
        ("POST", "/api/user-accounts", {"username": "newuser", "password": secret}),
        ("POST", "/api/user-accounts", [{"username": "u", "password": secret}]),
        (
            "PATCH",
            f"/api/user-accounts/{account['user_account_id']}",
            json.dumps({"password": secret}),
        ),
        ("PATCH", "/api/user-accounts/me", [{"password": own_password}]),
    ]

    for method, path, body in requests:
        response = await admin_client.request(method, path, json=body)
        assert response.status_code == 422, (method, path, response.text)
        assert secret not in response.text, (method, path, response.text)


@pytest.mark.parametrize("username", ["NaN", "Infinity", '["\\ud800"]'])
async def test_a_rejected_value_that_json_cannot_represent_returns_422(
    admin_client, username
):
    # Python reads each of these from a request body but cannot write it to a response.
    response = await admin_client.post(
        "/api/user-accounts",
        content=f'{{"username": {username}, "password": "p", "role_id": "r"}}',
        headers={"Content-Type": "application/json"},
    )
    validate_response(
        test_response=response,
        expected_error_code="UNPROCESSABLE_ENTITY_ERROR",
        expected_status_code=422,
    )
