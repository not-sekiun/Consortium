import uuid
from unittest.mock import AsyncMock

import httpx2
import pytest

from consortium.server.exceptions.infrastructure_exceptions.database_exceptions import (
    BaseDatabaseError,
)
from consortium.server.exceptions.service_exceptions.user_accounts_service_exceptions import (
    UserAccountIDNotFoundError,
)
from tests.api_tests.common_json_response_schemas import (
    FORBIDDEN_ERROR_JSON_SCHEMA,
    INVALID_UUID_ERROR_JSON_SCHEMA,
)
from tests.api_tests.framework_components_json_response_schemas import (
    ALL_USER_ACCOUNTS_JSON_SCHEMA,
    EMPTY_USER_ACCOUNT_PASSWORD_ERROR_JSON_SCHEMA,
    EMPTY_USER_ACCOUNT_USERNAME_ERROR_JSON_SCHEMA,
    INVALID_USER_ACCOUNT_ROLE_ERROR_JSON_SCHEMA,
    USER_ACCOUNT_AUTHENTICATION_ERROR_JSON_SCHEMA,
    USER_ACCOUNT_JSON_SCHEMA,
    USER_ACCOUNT_NOT_FOUND_ERROR_JSON_SCHEMA,
    USER_ACCOUNT_USERNAME_ALREADY_EXISTS_ERROR_JSON_SCHEMA,
)
from tests.api_tests.utils import get_all_user_account_ids, validate_response

pytestmark = pytest.mark.anyio


@pytest.mark.usefixtures("restore_default_user_accounts_after_test")
@pytest.mark.parametrize(
    "test_user_account",
    [
        (uuid.uuid4().hex, uuid.uuid4().hex, "ADMIN"),
        (uuid.uuid4().hex, uuid.uuid4().hex, "OPERATOR"),
        (uuid.uuid4().hex, uuid.uuid4().hex, "SPECTATOR"),
    ],
)
async def test_create_user_account(admin_client, client, role_ids, test_user_account):
    if client == admin_client:
        user_account = validate_response(
            test_response=await admin_client.post(
                "/api/user-accounts",
                json={
                    "username": test_user_account[0],
                    "password": test_user_account[1],
                    "role_id": role_ids[test_user_account[2]],
                },
            ),
            expected_json_schema=USER_ACCOUNT_JSON_SCHEMA,
            expected_status_code=201,
        ).json()
        validate_response(
            test_response=await admin_client.get(
                f"/api/user-accounts/{user_account['user_account_id']}",
            ),
            expected_json_schema=USER_ACCOUNT_JSON_SCHEMA,
            expected_status_code=200,
            validator_function=lambda r, u=test_user_account: (
                r.json()["username"] == u[0]
                and r.json()["password"] == u[1]
                and r.json()["role"]["name"] == u[2]
            ),
        )
    else:
        validate_response(
            test_response=await client.post(
                "/api/user-accounts",
                json={
                    "username": test_user_account[0],
                    "password": test_user_account[1],
                    "role_id": role_ids[test_user_account[2]],
                },
            ),
            expected_json_schema=FORBIDDEN_ERROR_JSON_SCHEMA,
            expected_status_code=403,
        )


@pytest.mark.usefixtures("restore_default_user_accounts_after_test")
async def test_create_user_account_with_duplicate_username(
    admin_client, client, role_ids
):
    """Duplicate username returns 409 with USER_ACCOUNT_USERNAME_ALREADY_EXISTS_ERROR."""
    if client == admin_client:
        validate_response(
            test_response=await admin_client.post(
                "/api/user-accounts",
                json={
                    "username": "admin",
                    "password": "somepass",
                    "role_id": role_ids["OPERATOR"],
                },
            ),
            expected_json_schema=USER_ACCOUNT_USERNAME_ALREADY_EXISTS_ERROR_JSON_SCHEMA,
            expected_status_code=409,
        )


async def test_get_own_user_account(client):
    validate_response(
        test_response=await client.get("/api/user-accounts/me"),
        expected_json_schema=USER_ACCOUNT_JSON_SCHEMA,
        expected_status_code=200,
    )


async def test_get_user_account_by_user_account_id(admin_client, client):
    all_ids = await get_all_user_account_ids(admin_client)
    if client == admin_client:
        for ua_id in all_ids:
            validate_response(
                test_response=await client.get(f"/api/user-accounts/{ua_id}"),
                expected_json_schema=USER_ACCOUNT_JSON_SCHEMA,
                expected_status_code=200,
            )
        # Non-UUID4 string: 422
        validate_response(
            test_response=await client.get("/api/user-accounts/not-a-valid-uuid"),
            expected_json_schema=INVALID_UUID_ERROR_JSON_SCHEMA,
            expected_status_code=422,
        )
        # Valid UUID4 that does not exist: 404
        validate_response(
            test_response=await client.get(
                "/api/user-accounts/00000000-0000-4000-8000-000000000070"
            ),
            expected_json_schema=USER_ACCOUNT_NOT_FOUND_ERROR_JSON_SCHEMA,
            expected_status_code=404,
        )
    else:
        for ua_id in all_ids:
            validate_response(
                test_response=await client.get(f"/api/user-accounts/{ua_id}"),
                expected_json_schema=FORBIDDEN_ERROR_JSON_SCHEMA,
                expected_status_code=403,
            )
        # Non-UUID4 string: 403 (auth fires before UUID validation)
        validate_response(
            test_response=await client.get("/api/user-accounts/not-a-valid-uuid"),
            expected_json_schema=FORBIDDEN_ERROR_JSON_SCHEMA,
            expected_status_code=403,
        )


async def test_get_all_user_accounts(admin_client, client):
    if client == admin_client:
        validate_response(
            test_response=await client.get("/api/user-accounts/all"),
            expected_json_schema=ALL_USER_ACCOUNTS_JSON_SCHEMA,
            expected_status_code=200,
        )
    else:
        validate_response(
            test_response=await client.get("/api/user-accounts/all"),
            expected_json_schema=FORBIDDEN_ERROR_JSON_SCHEMA,
            expected_status_code=403,
        )


@pytest.mark.usefixtures("restore_default_user_accounts_after_test")
async def test_update_user_account_username_by_user_account_id(admin_client, client):
    new_username = uuid.uuid4().hex
    user = (await client.get("/api/users/me")).json()
    user_account_id = user["user_account"]["user_account_id"]

    if client == admin_client:
        validate_response(
            test_response=await client.patch(
                f"/api/user-accounts/{user_account_id}",
                json={"username": new_username},
            ),
            expected_json_schema=USER_ACCOUNT_JSON_SCHEMA,
            expected_status_code=200,
            validator_function=lambda r: r.json()["username"] == new_username,
        )
    else:
        validate_response(
            test_response=await client.patch(
                f"/api/user-accounts/{user_account_id}",
                json={"username": new_username},
            ),
            expected_json_schema=FORBIDDEN_ERROR_JSON_SCHEMA,
            expected_status_code=403,
        )


@pytest.mark.usefixtures("restore_default_user_accounts_after_test")
async def test_update_user_account_password_by_user_account_id(admin_client, client):
    user_account = (await client.get("/api/user-accounts/me")).json()
    user_account_id = user_account["user_account_id"]
    new_password = uuid.uuid4().hex

    if client == admin_client:
        validate_response(
            test_response=await client.patch(
                f"/api/user-accounts/{user_account_id}",
                json={"password": new_password},
            ),
            expected_json_schema=USER_ACCOUNT_JSON_SCHEMA,
            expected_status_code=200,
            validator_function=lambda r: r.json()["password"] == new_password,
        )
    else:
        validate_response(
            test_response=await client.patch(
                f"/api/user-accounts/{user_account_id}",
                json={"password": new_password},
            ),
            expected_json_schema=FORBIDDEN_ERROR_JSON_SCHEMA,
            expected_status_code=403,
        )


@pytest.mark.usefixtures("restore_default_user_accounts_after_test")
async def test_update_user_account_role_by_user_account_id(
    admin_client, client, role_ids
):
    old_to_new_role = {"ADMIN": "ADMIN", "OPERATOR": "SPECTATOR", "SPECTATOR": "ADMIN"}
    user_account = (await client.get("/api/user-accounts/me")).json()
    user_account_id = user_account["user_account_id"]
    new_role = old_to_new_role[user_account["role"]["name"]]

    if client == admin_client:
        validate_response(
            test_response=await client.patch(
                f"/api/user-accounts/{user_account_id}",
                json={"role_id": role_ids[new_role]},
            ),
            expected_json_schema=USER_ACCOUNT_JSON_SCHEMA,
            expected_status_code=200,
            validator_function=lambda r: r.json()["role"]["name"] == new_role,
        )
    else:
        validate_response(
            test_response=await client.patch(
                f"/api/user-accounts/{user_account_id}",
                json={"role_id": role_ids[new_role]},
            ),
            expected_json_schema=FORBIDDEN_ERROR_JSON_SCHEMA,
            expected_status_code=403,
        )


@pytest.mark.usefixtures("restore_default_user_accounts_after_test")
async def test_update_user_account_by_user_account_id(admin_client, client, role_ids):
    old_to_new_role = {"ADMIN": "ADMIN", "OPERATOR": "SPECTATOR", "SPECTATOR": "ADMIN"}

    if client == admin_client:
        all_ids = await get_all_user_account_ids(admin_client)
        for ua_id in all_ids:
            ua = (await admin_client.get(f"/api/user-accounts/{ua_id}")).json()
            new_username = uuid.uuid4().hex
            new_password = uuid.uuid4().hex
            new_role = old_to_new_role[ua["role"]["name"]]
            validate_response(
                test_response=await admin_client.patch(
                    f"/api/user-accounts/{ua_id}",
                    json={
                        "username": new_username,
                        "password": new_password,
                        "role_id": role_ids[new_role],
                    },
                ),
                expected_json_schema=USER_ACCOUNT_JSON_SCHEMA,
                expected_status_code=200,
                validator_function=lambda r, u=new_username, p=new_password, ro=new_role: (
                    r.json()["username"] == u
                    and r.json()["password"] == p
                    and r.json()["role"]["name"] == ro
                ),
            )
    else:
        all_ids = await get_all_user_account_ids(admin_client)
        for ua_id in all_ids:
            validate_response(
                test_response=await client.patch(
                    f"/api/user-accounts/{ua_id}",
                    json={
                        "username": uuid.uuid4().hex,
                        "password": uuid.uuid4().hex,
                        "role_id": role_ids["OPERATOR"],
                    },
                ),
                expected_json_schema=FORBIDDEN_ERROR_JSON_SCHEMA,
                expected_status_code=403,
            )


@pytest.mark.usefixtures("restore_default_user_accounts_after_test")
async def test_update_user_account_by_user_account_id_not_found(admin_client):
    """Patching a non-existent (valid UUID4) user account returns 404."""
    fake_uuid = "00000000-0000-4000-8000-000000000000"
    validate_response(
        test_response=await admin_client.patch(
            f"/api/user-accounts/{fake_uuid}",
            json={"username": "newname"},
        ),
        expected_json_schema=USER_ACCOUNT_NOT_FOUND_ERROR_JSON_SCHEMA,
        expected_status_code=404,
    )


async def test_update_user_account_by_invalid_uuid_returns_422(admin_client):
    """PATCH /api/user-accounts/{id} with non-UUID4 string returns 422."""
    validate_response(
        test_response=await admin_client.patch(
            "/api/user-accounts/not-a-valid-uuid",
            json={"username": "newname"},
        ),
        expected_json_schema=INVALID_UUID_ERROR_JSON_SCHEMA,
        expected_status_code=422,
    )


@pytest.mark.usefixtures("restore_default_user_accounts_after_test")
async def test_update_own_user_account(admin_client, operator_client, client):
    """PATCH /api/user-accounts/me — admins and operators can update own account."""
    new_username = uuid.uuid4().hex

    if client in (admin_client, operator_client):
        user_account = (await client.get("/api/user-accounts/me")).json()
        old_password = user_account["password"]

        validate_response(
            test_response=await client.patch(
                "/api/user-accounts/me",
                json={
                    "username": new_username,
                    "password": {
                        "old_password": old_password,
                        "new_password": uuid.uuid4().hex,
                    },
                },
            ),
            expected_json_schema=USER_ACCOUNT_JSON_SCHEMA,
            expected_status_code=200,
            validator_function=lambda r: r.json()["username"] == new_username,
        )
    else:
        # Spectators do not have UPDATE_OWN_USER_ACCOUNT permission
        validate_response(
            test_response=await client.patch(
                "/api/user-accounts/me",
                json={"username": new_username},
            ),
            expected_json_schema=FORBIDDEN_ERROR_JSON_SCHEMA,
            expected_status_code=403,
        )


@pytest.mark.usefixtures("restore_default_user_accounts_after_test")
async def test_update_own_user_account_wrong_old_password(admin_client):
    """Wrong old_password on PATCH /api/user-accounts/me returns 403."""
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
        expected_json_schema=USER_ACCOUNT_AUTHENTICATION_ERROR_JSON_SCHEMA,
        expected_status_code=403,
    )


@pytest.mark.usefixtures("restore_default_user_accounts_after_test")
async def test_delete_user_account_by_user_account_id(admin_client, client):
    if client == admin_client:
        own_id = (await admin_client.get("/api/user-accounts/me")).json()[
            "user_account_id"
        ]
        all_ids = await get_all_user_account_ids(admin_client)
        other_ids = [ua_id for ua_id in all_ids if ua_id != own_id]
        for ua_id in other_ids:
            validate_response(
                test_response=await client.delete(f"/api/user-accounts/{ua_id}"),
                expected_status_code=204,
            )
            validate_response(
                test_response=await client.get(f"/api/user-accounts/{ua_id}"),
                expected_json_schema=USER_ACCOUNT_NOT_FOUND_ERROR_JSON_SCHEMA,
                expected_status_code=404,
            )
        # Deleting the caller's own account revokes their session immediately.
        validate_response(
            test_response=await client.delete(f"/api/user-accounts/{own_id}"),
            expected_status_code=204,
        )
        validate_response(
            test_response=await client.get(f"/api/user-accounts/{own_id}"),
            expected_status_code=401,
        )
    else:
        all_ids = await get_all_user_account_ids(admin_client)
        for ua_id in all_ids:
            validate_response(
                test_response=await client.delete(f"/api/user-accounts/{ua_id}"),
                expected_json_schema=FORBIDDEN_ERROR_JSON_SCHEMA,
                expected_status_code=403,
            )


@pytest.mark.usefixtures("restore_default_user_accounts_after_test")
async def test_delete_user_account_not_found(admin_client):
    """Deleting a non-existent (valid UUID4) user account returns 404."""
    fake_uuid = "00000000-0000-4000-8000-000000000001"
    validate_response(
        test_response=await admin_client.delete(f"/api/user-accounts/{fake_uuid}"),
        expected_json_schema=USER_ACCOUNT_NOT_FOUND_ERROR_JSON_SCHEMA,
        expected_status_code=404,
    )


async def test_delete_user_account_by_invalid_uuid_returns_422(admin_client):
    """DELETE /api/user-accounts/{id} with non-UUID4 string returns 422."""
    validate_response(
        test_response=await admin_client.delete("/api/user-accounts/not-a-valid-uuid"),
        expected_json_schema=INVALID_UUID_ERROR_JSON_SCHEMA,
        expected_status_code=422,
    )


async def test_create_user_account_with_empty_username(admin_client, role_ids):
    """POST /api/user-accounts with an empty username returns 422."""
    validate_response(
        test_response=await admin_client.post(
            "/api/user-accounts",
            json={
                "username": "",
                "password": "somepass",
                "role_id": role_ids["OPERATOR"],
            },
        ),
        expected_json_schema=EMPTY_USER_ACCOUNT_USERNAME_ERROR_JSON_SCHEMA,
        expected_status_code=422,
    )


async def test_create_user_account_with_empty_password(admin_client, role_ids):
    """POST /api/user-accounts with an empty password returns 422."""
    validate_response(
        test_response=await admin_client.post(
            "/api/user-accounts",
            json={
                "username": "newuser",
                "password": "",
                "role_id": role_ids["OPERATOR"],
            },
        ),
        expected_json_schema=EMPTY_USER_ACCOUNT_PASSWORD_ERROR_JSON_SCHEMA,
        expected_status_code=422,
    )


async def test_create_user_account_with_unknown_role_id(admin_client):
    """POST /api/user-accounts with a role ID no role has returns 422."""
    role_id = str(uuid.uuid4())
    validate_response(
        test_response=await admin_client.post(
            "/api/user-accounts",
            json={"username": "newuser", "password": "somepass", "role_id": role_id},
        ),
        expected_json_schema=INVALID_USER_ACCOUNT_ROLE_ERROR_JSON_SCHEMA,
        expected_status_code=422,
        validator_function=lambda r: (
            r.json()["error"]["detail"] == {"role_id": role_id}
        ),
    )
    assert "newuser" not in {
        account["username"]
        for account in (await admin_client.get("/api/user-accounts/all")).json()
    }


async def test_update_user_account_with_unknown_role_id(admin_client, operator_client):
    """PATCH /api/user-accounts/{id} with a role ID no role has returns 422."""
    operator_account = (await operator_client.get("/api/user-accounts/me")).json()
    validate_response(
        test_response=await admin_client.patch(
            f"/api/user-accounts/{operator_account['user_account_id']}",
            json={"username": "renamed", "role_id": str(uuid.uuid4())},
        ),
        expected_json_schema=INVALID_USER_ACCOUNT_ROLE_ERROR_JSON_SCHEMA,
        expected_status_code=422,
    )
    assert (await operator_client.get("/api/user-accounts/me")).json() == (
        operator_account
    )


async def test_update_own_user_account_with_empty_username(admin_client):
    """PATCH /api/user-accounts/me with an empty username returns 422."""
    validate_response(
        test_response=await admin_client.patch(
            "/api/user-accounts/me",
            json={"username": ""},
        ),
        expected_json_schema=EMPTY_USER_ACCOUNT_USERNAME_ERROR_JSON_SCHEMA,
        expected_status_code=422,
    )


async def test_update_own_user_account_with_empty_new_password(admin_client):
    """PATCH /api/user-accounts/me with an empty new_password returns 422."""
    validate_response(
        test_response=await admin_client.patch(
            "/api/user-accounts/me",
            json={"password": {"old_password": "admin", "new_password": ""}},
        ),
        expected_json_schema=EMPTY_USER_ACCOUNT_PASSWORD_ERROR_JSON_SCHEMA,
        expected_status_code=422,
    )


async def test_update_own_user_account_with_duplicate_username(admin_client):
    """PATCH /api/user-accounts/me with a username already taken returns 409."""
    validate_response(
        test_response=await admin_client.patch(
            "/api/user-accounts/me",
            json={"username": "operator"},
        ),
        expected_json_schema=USER_ACCOUNT_USERNAME_ALREADY_EXISTS_ERROR_JSON_SCHEMA,
        expected_status_code=409,
    )


async def test_update_user_account_by_id_with_empty_username(admin_client):
    """PATCH /api/user-accounts/{id} with an empty username returns 422."""
    user_account = (await admin_client.get("/api/user-accounts/me")).json()
    validate_response(
        test_response=await admin_client.patch(
            f"/api/user-accounts/{user_account['user_account_id']}",
            json={"username": ""},
        ),
        expected_json_schema=EMPTY_USER_ACCOUNT_USERNAME_ERROR_JSON_SCHEMA,
        expected_status_code=422,
    )


async def test_update_user_account_by_id_with_empty_password(admin_client):
    """PATCH /api/user-accounts/{id} with an empty password returns 422."""
    user_account = (await admin_client.get("/api/user-accounts/me")).json()
    validate_response(
        test_response=await admin_client.patch(
            f"/api/user-accounts/{user_account['user_account_id']}",
            json={"password": ""},
        ),
        expected_json_schema=EMPTY_USER_ACCOUNT_PASSWORD_ERROR_JSON_SCHEMA,
        expected_status_code=422,
    )


async def test_update_user_account_by_id_with_duplicate_username(admin_client):
    """PATCH /api/user-accounts/{id} with an already-taken username returns 409."""
    user_account = (await admin_client.get("/api/user-accounts/me")).json()
    validate_response(
        test_response=await admin_client.patch(
            f"/api/user-accounts/{user_account['user_account_id']}",
            json={"username": "operator"},
        ),
        expected_json_schema=USER_ACCOUNT_USERNAME_ALREADY_EXISTS_ERROR_JSON_SCHEMA,
        expected_status_code=409,
    )


@pytest.mark.usefixtures("restore_default_user_accounts_after_test")
async def test_update_own_password_keeps_current_session_and_revokes_other_sessions(
    app,
    services,
    operator_client,
):
    """PATCH /api/user-accounts/me password change keeps caller active and revokes peers."""
    operator_account = (
        await services.user_accounts_service.get_user_account_by_username(
            username="operator",
        )
    )
    second_session = services.users_service.create_user(user_account=operator_account)
    second_client = httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app),
        base_url="http://test",
        headers={
            "Authorization": (
                f"Bearer {second_session.json_web_token.to_json()['access_token']}"
            ),
        },
    )
    try:
        assert (await second_client.get("/api/users/me")).status_code == 200

        patch_response = await operator_client.patch(
            "/api/user-accounts/me",
            json={
                "password": {
                    "old_password": "operator",
                    "new_password": uuid.uuid4().hex,
                },
            },
        )
        assert patch_response.status_code == 200
        assert (await operator_client.get("/api/users/me")).status_code == 200
        assert (await second_client.get("/api/users/me")).status_code == 401
    finally:
        await second_client.aclose()


@pytest.mark.usefixtures("restore_default_user_accounts_after_test")
async def test_update_other_user_account_password_revokes_all_target_sessions(
    admin_client,
    operator_client,
):
    """PATCH /api/user-accounts/{id} password change revokes all sessions of target."""
    operator_account = (await operator_client.get("/api/user-accounts/me")).json()
    patch_response = await admin_client.patch(
        f"/api/user-accounts/{operator_account['user_account_id']}",
        json={"password": uuid.uuid4().hex},
    )
    assert patch_response.status_code == 200
    assert (await operator_client.get("/api/users/me")).status_code == 401


@pytest.mark.usefixtures("restore_default_user_accounts_after_test")
async def test_update_own_username_keeps_session_and_updates_user_view(
    operator_client,
):
    """PATCH /api/user-accounts/me username change keeps session and updates /users/me."""
    new_username = f"operator-{uuid.uuid4().hex[:8]}"
    patch_response = await operator_client.patch(
        "/api/user-accounts/me",
        json={"username": new_username},
    )
    assert patch_response.status_code == 200
    me_response = await operator_client.get("/api/users/me")
    assert me_response.status_code == 200
    assert me_response.json()["username"] == new_username
    assert me_response.json()["user_account"]["username"] == new_username


@pytest.mark.usefixtures("restore_default_user_accounts_after_test")
async def test_update_user_account_role_revokes_all_target_sessions(
    admin_client,
    operator_client,
    role_ids,
):
    """PATCH /api/user-accounts/{id} role change revokes all sessions of target."""
    operator_account = (await operator_client.get("/api/user-accounts/me")).json()
    patch_response = await admin_client.patch(
        f"/api/user-accounts/{operator_account['user_account_id']}",
        json={"role_id": role_ids["SPECTATOR"]},
    )
    assert patch_response.status_code == 200
    assert (await operator_client.get("/api/users/me")).status_code == 401


@pytest.mark.usefixtures("restore_default_user_accounts_after_test")
async def test_update_own_unchanged_password_leaves_peer_sessions_active(
    app,
    services,
    operator_client,
):
    """PATCH /api/user-accounts/me with unchanged password leaves peer sessions active."""
    operator_account = (
        await services.user_accounts_service.get_user_account_by_username(
            username="operator",
        )
    )
    second_session = services.users_service.create_user(user_account=operator_account)
    second_client = httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app),
        base_url="http://test",
        headers={
            "Authorization": (
                f"Bearer {second_session.json_web_token.to_json()['access_token']}"
            ),
        },
    )
    try:
        patch_response = await operator_client.patch(
            "/api/user-accounts/me",
            json={
                "password": {
                    "old_password": "operator",
                    "new_password": "operator",
                },
            },
        )
        assert patch_response.status_code == 200
        assert (await operator_client.get("/api/users/me")).status_code == 200
        assert (await second_client.get("/api/users/me")).status_code == 200
    finally:
        await second_client.aclose()


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("method", "path", "database_method", "body", "expected_status"),
    [
        ("GET", "/api/user-accounts/all", "get_all_user_accounts", None, 500),
        (
            "GET",
            "/api/user-accounts/me",
            "get_user_account_by_user_account_id",
            None,
            500,
        ),
        (
            "GET",
            "/api/user-accounts/{account_id}",
            "get_user_account_by_user_account_id",
            None,
            500,
        ),
        (
            "POST",
            "/api/user-accounts",
            "create_user_account",
            # The mocked database never checks the role.
            {
                "username": "new",
                "password": "private-password",
                "role_id": str(uuid.uuid4()),
            },
            500,
        ),
        (
            "PATCH",
            "/api/user-accounts/me",
            "update_user_account_by_user_account_id",
            {"username": "renamed"},
            500,
        ),
        (
            "PATCH",
            "/api/user-accounts/{account_id}",
            "update_user_account_by_user_account_id",
            {"username": "renamed"},
            500,
        ),
        (
            "DELETE",
            "/api/user-accounts/{account_id}",
            "delete_user_account_by_user_account_id",
            None,
            500,
        ),
        (
            "POST",
            "/api/logout/user-account/{account_id}",
            "get_user_account_by_user_account_id",
            None,
            500,
        ),
        ("POST", "/api/login", "get_user_account_by_username", None, 401),
    ],
)
async def test_database_failures_are_hidden_by_api(
    admin_client,
    services,
    monkeypatch,
    method,
    path,
    database_method,
    body,
    expected_status,
):
    account = await services.user_accounts_service.get_user_account_by_username(
        username="admin"
    )
    monkeypatch.setattr(
        services.user_accounts_service._user_accounts_database,
        database_method,
        AsyncMock(side_effect=BaseDatabaseError(message="Internal database fault.")),
    )
    arguments = {"json": body} if body is not None else {}
    if path == "/api/login":
        arguments = {"data": {"username": "admin", "password": "admin"}}
    response = await admin_client.request(
        method=method,
        url=path.format(account_id=account.user_account_id),
        **arguments,
    )
    assert response.status_code == expected_status
    assert "Internal database fault" not in response.text
    assert "private-password" not in response.text
    if expected_status == 401:
        assert response.content == b""


@pytest.mark.anyio
async def test_update_own_user_account_returns_404_when_deleted_mid_request(
    operator_client,
    services,
    monkeypatch,
):
    operator_account = (
        await services.user_accounts_service.get_user_account_by_username(
            username="operator",
        )
    )
    monkeypatch.setattr(
        services.user_accounts_service,
        "update_user_account_by_user_account_id",
        AsyncMock(
            side_effect=UserAccountIDNotFoundError(
                user_account_id=str(operator_account.user_account_id),
            ),
        ),
    )

    response = await operator_client.patch(
        "/api/user-accounts/me",
        json={"username": "operator-renamed"},
    )
    assert response.status_code == 404
