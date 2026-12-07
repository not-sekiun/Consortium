import uuid

import httpx2
import pytest

from consortium.server.objects.role_objects import DEFAULT_ROLES
from consortium.server.objects.user_account_objects import UserPermissions
from tests.api_tests.common_json_response_schemas import (
    FORBIDDEN_ERROR_JSON_SCHEMA,
    INVALID_UUID_ERROR_JSON_SCHEMA,
)
from tests.api_tests.framework_components_json_response_schemas import (
    ALL_ROLES_JSON_SCHEMA,
    EMPTY_ROLE_NAME_ERROR_JSON_SCHEMA,
    ROLE_IN_USE_ERROR_JSON_SCHEMA,
    ROLE_JSON_SCHEMA,
    ROLE_NAME_ALREADY_EXISTS_ERROR_JSON_SCHEMA,
    ROLE_NOT_FOUND_ERROR_JSON_SCHEMA,
)
from tests.api_tests.utils import validate_response

pytestmark = pytest.mark.anyio

DEFAULT_ROLE_NAMES = {role.name for role in DEFAULT_ROLES}


@pytest.fixture
async def delete_custom_roles_after_test(services):
    yield
    # Accounts holding a custom role go first, or the role cannot be deleted.
    custom_roles = [
        role
        for role in await services.authorization_service.get_all_roles()
        if role.name not in DEFAULT_ROLE_NAMES
    ]
    custom_role_ids = {role.role_id for role in custom_roles}
    for account in await services.user_accounts_service.get_all_user_accounts():
        if account.role.role_id in custom_role_ids:
            await services.user_accounts_service.delete_user_account_by_user_account_id(
                user_account_id=account.user_account_id
            )
    for role in custom_roles:
        await services.authorization_service.delete_role_by_role_id(
            role_id=role.role_id
        )


async def _create_role(admin_client, name, permissions) -> dict:
    response = await admin_client.post(
        "/api/roles",
        json={"name": name, "description": "", "permissions": permissions},
    )
    assert response.status_code == 201, response.text
    return response.json()


async def test_get_all_roles(admin_client, client):
    if client == admin_client:
        validate_response(
            test_response=await client.get("/api/roles/all"),
            expected_json_schema=ALL_ROLES_JSON_SCHEMA,
            expected_status_code=200,
            validator_function=lambda r: (
                {role["name"]: set(role["permissions"]) for role in r.json()}
                == {
                    role.name: {str(p) for p in role.permissions}
                    for role in DEFAULT_ROLES
                }
            ),
        )
    else:
        validate_response(
            test_response=await client.get("/api/roles/all"),
            expected_json_schema=FORBIDDEN_ERROR_JSON_SCHEMA,
            expected_status_code=403,
        )


async def test_get_role_by_role_id(admin_client, client, role_ids):
    if client == admin_client:
        for name, role_id in role_ids.items():
            validate_response(
                test_response=await client.get(f"/api/roles/{role_id}"),
                expected_json_schema=ROLE_JSON_SCHEMA,
                expected_status_code=200,
                validator_function=lambda r, n=name: r.json()["name"] == n,
            )
        validate_response(
            test_response=await client.get("/api/roles/not-a-valid-uuid"),
            expected_json_schema=INVALID_UUID_ERROR_JSON_SCHEMA,
            expected_status_code=422,
        )
        validate_response(
            test_response=await client.get(
                "/api/roles/00000000-0000-4000-8000-000000000071"
            ),
            expected_json_schema=ROLE_NOT_FOUND_ERROR_JSON_SCHEMA,
            expected_status_code=404,
        )
    else:
        validate_response(
            test_response=await client.get(f"/api/roles/{role_ids['ADMIN']}"),
            expected_json_schema=FORBIDDEN_ERROR_JSON_SCHEMA,
            expected_status_code=403,
        )


@pytest.mark.usefixtures("delete_custom_roles_after_test")
async def test_create_role(admin_client, client):
    body = {
        "name": f"AUDITOR_{uuid.uuid4().hex[:8]}",
        "description": "Reads agents.",
        "permissions": [str(UserPermissions.READ_ALL_AGENTS)],
    }
    if client == admin_client:
        role = validate_response(
            test_response=await client.post("/api/roles", json=body),
            expected_json_schema=ROLE_JSON_SCHEMA,
            expected_status_code=201,
            validator_function=lambda r: (
                (r.json()["name"], r.json()["description"], r.json()["permissions"])
                == (body["name"], body["description"], body["permissions"])
            ),
        ).json()
        validate_response(
            test_response=await client.get(f"/api/roles/{role['role_id']}"),
            expected_json_schema=ROLE_JSON_SCHEMA,
            expected_status_code=200,
            validator_function=lambda r: r.json() == role,
        )
    else:
        validate_response(
            test_response=await client.post("/api/roles", json=body),
            expected_json_schema=FORBIDDEN_ERROR_JSON_SCHEMA,
            expected_status_code=403,
        )


@pytest.mark.usefixtures("delete_custom_roles_after_test")
async def test_create_role_rejects_bad_names_and_permissions(admin_client):
    validate_response(
        test_response=await admin_client.post(
            "/api/roles", json={"name": "ADMIN", "permissions": []}
        ),
        expected_json_schema=ROLE_NAME_ALREADY_EXISTS_ERROR_JSON_SCHEMA,
        expected_status_code=409,
    )
    for blank in ("", "   "):
        validate_response(
            test_response=await admin_client.post(
                "/api/roles", json={"name": blank, "permissions": []}
            ),
            expected_json_schema=EMPTY_ROLE_NAME_ERROR_JSON_SCHEMA,
            expected_status_code=422,
        )
    response = await admin_client.post(
        "/api/roles", json={"name": "BAD", "permissions": ["NOT_A_PERMISSION"]}
    )
    assert response.status_code == 422
    assert "BAD" not in {
        role["name"] for role in (await admin_client.get("/api/roles/all")).json()
    }


@pytest.mark.usefixtures("delete_custom_roles_after_test")
async def test_update_role_by_role_id(admin_client, client):
    role = await _create_role(
        admin_client=admin_client,
        name=f"AUDITOR_{uuid.uuid4().hex[:8]}",
        permissions=[str(UserPermissions.READ_ALL_AGENTS)],
    )
    new_name = f"RENAMED_{uuid.uuid4().hex[:8]}"
    if client == admin_client:
        validate_response(
            test_response=await client.patch(
                f"/api/roles/{role['role_id']}", json={"name": new_name}
            ),
            expected_json_schema=ROLE_JSON_SCHEMA,
            expected_status_code=200,
            validator_function=lambda r: r.json() == {**role, "name": new_name},
        )
        validate_response(
            test_response=await client.patch(
                f"/api/roles/{role['role_id']}",
                json={"permissions": [str(UserPermissions.READ_ALL_LISTENERS)]},
            ),
            expected_json_schema=ROLE_JSON_SCHEMA,
            expected_status_code=200,
            validator_function=lambda r: (
                r.json()
                == {
                    **role,
                    "name": new_name,
                    "permissions": [str(UserPermissions.READ_ALL_LISTENERS)],
                }
            ),
        )
    else:
        validate_response(
            test_response=await client.patch(
                f"/api/roles/{role['role_id']}", json={"name": new_name}
            ),
            expected_json_schema=FORBIDDEN_ERROR_JSON_SCHEMA,
            expected_status_code=403,
        )


@pytest.mark.usefixtures("delete_custom_roles_after_test")
async def test_update_role_rejects_bad_requests(admin_client):
    role = await _create_role(
        admin_client=admin_client,
        name=f"AUDITOR_{uuid.uuid4().hex[:8]}",
        permissions=[],
    )
    validate_response(
        test_response=await admin_client.patch(
            f"/api/roles/{role['role_id']}", json={"name": "OPERATOR"}
        ),
        expected_json_schema=ROLE_NAME_ALREADY_EXISTS_ERROR_JSON_SCHEMA,
        expected_status_code=409,
    )
    for blank in ("", "   "):
        validate_response(
            test_response=await admin_client.patch(
                f"/api/roles/{role['role_id']}", json={"name": blank}
            ),
            expected_json_schema=EMPTY_ROLE_NAME_ERROR_JSON_SCHEMA,
            expected_status_code=422,
        )
    validate_response(
        test_response=await admin_client.patch(
            "/api/roles/00000000-0000-4000-8000-000000000072", json={"name": "X"}
        ),
        expected_json_schema=ROLE_NOT_FOUND_ERROR_JSON_SCHEMA,
        expected_status_code=404,
    )
    validate_response(
        test_response=await admin_client.patch(
            "/api/roles/not-a-valid-uuid", json={"name": "X"}
        ),
        expected_json_schema=INVALID_UUID_ERROR_JSON_SCHEMA,
        expected_status_code=422,
    )
    assert (await admin_client.get(f"/api/roles/{role['role_id']}")).json() == role


@pytest.mark.usefixtures("delete_custom_roles_after_test")
async def test_delete_role_by_role_id(admin_client, client):
    role = await _create_role(
        admin_client=admin_client,
        name=f"AUDITOR_{uuid.uuid4().hex[:8]}",
        permissions=[],
    )
    if client == admin_client:
        validate_response(
            test_response=await client.delete(f"/api/roles/{role['role_id']}"),
            expected_status_code=204,
        )
        validate_response(
            test_response=await client.get(f"/api/roles/{role['role_id']}"),
            expected_json_schema=ROLE_NOT_FOUND_ERROR_JSON_SCHEMA,
            expected_status_code=404,
        )
        validate_response(
            test_response=await client.delete(f"/api/roles/{role['role_id']}"),
            expected_json_schema=ROLE_NOT_FOUND_ERROR_JSON_SCHEMA,
            expected_status_code=404,
        )
    else:
        validate_response(
            test_response=await client.delete(f"/api/roles/{role['role_id']}"),
            expected_json_schema=FORBIDDEN_ERROR_JSON_SCHEMA,
            expected_status_code=403,
        )


async def test_delete_role_held_by_an_account_is_refused(admin_client, role_ids):
    validate_response(
        test_response=await admin_client.delete(f"/api/roles/{role_ids['OPERATOR']}"),
        expected_json_schema=ROLE_IN_USE_ERROR_JSON_SCHEMA,
        expected_status_code=409,
    )
    assert (await admin_client.get(f"/api/roles/{role_ids['OPERATOR']}")).json()[
        "name"
    ] == "OPERATOR"


@pytest.mark.usefixtures("delete_custom_roles_after_test")
async def test_role_permission_changes_apply_to_live_sessions(app, admin_client):
    role = await _create_role(
        admin_client=admin_client,
        name=f"READER_{uuid.uuid4().hex[:8]}",
        permissions=[str(UserPermissions.READ_OWN_USER)],
    )
    username = f"reader-{uuid.uuid4().hex[:8]}"
    created = await admin_client.post(
        "/api/user-accounts",
        json={"username": username, "password": "secret", "role_id": role["role_id"]},
    )
    assert created.status_code == 201, created.text
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app), base_url="http://test"
    ) as reader_client:
        login = await reader_client.post(
            "/api/login", data={"username": username, "password": "secret"}
        )
        reader_client.headers["Authorization"] = (
            f"Bearer {login.json()['access_token']}"
        )
        assert (await reader_client.get("/api/users/me")).status_code == 200

        await admin_client.patch(
            f"/api/roles/{role['role_id']}", json={"permissions": []}
        )

        assert (await reader_client.get("/api/users/me")).status_code == 403
