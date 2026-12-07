import pytest

from consortium.server.objects.role_objects import DEFAULT_ROLES
from tests.api_tests.common_json_response_schemas import (
    FORBIDDEN_ERROR_JSON_SCHEMA,
    INVALID_UUID_ERROR_JSON_SCHEMA,
)
from tests.api_tests.framework_components_json_response_schemas import (
    ALL_ROLES_JSON_SCHEMA,
    ROLE_JSON_SCHEMA,
    ROLE_NOT_FOUND_ERROR_JSON_SCHEMA,
)
from tests.api_tests.utils import validate_response

pytestmark = pytest.mark.anyio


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
