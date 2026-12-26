from datetime import datetime

import pytest

from consortium.api.models.user_models import UserModel
from tests.api_tests.utils import validate_response
from tests.api_tests.websocket_helpers import issue_ticket_over_http

pytestmark = pytest.mark.anyio


# Read by another session, so that reading it is not activity on the session itself.
async def _get_last_active(admin_client, user_id: str) -> datetime:
    response = await admin_client.get(f"/api/users/{user_id}")
    return UserModel.model_validate(response.json()).datetime_last_active


async def test_get_own_user(client):
    validate_response(
        test_response=await client.get("/api/users/me"),
        expected_model=UserModel,
        expected_status_code=200,
    )


async def test_get_all_users(client):
    """All roles can GET /api/users/all."""
    validate_response(
        test_response=await client.get("/api/users/all"),
        expected_model=list[UserModel],
        expected_status_code=200,
    )


async def test_get_user_by_user_id(admin_client, client):
    """All roles can GET /api/users/{user_id}."""
    all_users_response = await admin_client.get("/api/users/all")
    all_user_ids = [user["user_id"] for user in all_users_response.json()]

    for user_id in all_user_ids:
        validate_response(
            test_response=await client.get(f"/api/users/{user_id}"),
            expected_model=UserModel,
            expected_status_code=200,
        )
    # Non-UUID4 string: 422 (UUID validation fires before auth)
    validate_response(
        test_response=await client.get("/api/users/invalid-user-id"),
        expected_error_code="INVALID_UUID_ERROR",
        expected_status_code=422,
    )
    # Valid UUID4 that does not exist: 404
    validate_response(
        test_response=await client.get(
            "/api/users/00000000-0000-4000-8000-000000000050"
        ),
        expected_error_code="USER_NOT_FOUND_ERROR",
        expected_status_code=404,
    )


async def test_request_updates_last_active(admin_client, operator_client):
    user_id = (await operator_client.get("/api/users/me")).json()["user_id"]
    before = await _get_last_active(admin_client, user_id)
    assert await _get_last_active(admin_client, user_id) == before

    await operator_client.get("/api/users/me")

    assert await _get_last_active(admin_client, user_id) > before


async def test_websocket_handshake_updates_last_active(
    admin_client, operator_client, ws
):
    user_id = (await operator_client.get("/api/users/me")).json()["user_id"]
    ticket = await issue_ticket_over_http(operator_client)
    before = await _get_last_active(admin_client, user_id)

    assert await ws.open(query_params={"ticket": ticket})

    assert await _get_last_active(admin_client, user_id) > before


async def test_update_own_display_name(client):
    # Returned as it was sent: whoever shows it escapes it.
    display_name = "Updated \x1b[2J\u202e\nName"
    current_user = (await client.get("/api/users/me")).json()
    original_display_name = current_user["display_name"]

    updated = validate_response(
        test_response=await client.patch(
            "/api/users/me",
            json={"display_name": display_name},
        ),
        expected_model=UserModel,
        expected_status_code=200,
    )
    assert updated.json()["display_name"] == display_name

    validate_response(
        test_response=await client.patch(
            "/api/users/me",
            json={"display_name": original_display_name},
        ),
        expected_model=UserModel,
        expected_status_code=200,
    )


async def test_update_user_display_name_by_user_id(
    admin_client, operator_client, spectator_client, client
):
    all_users = (await admin_client.get("/api/users/all")).json()
    current_user = (await client.get("/api/users/me")).json()
    target_user = next(u for u in all_users if u["user_id"] != current_user["user_id"])
    target_user_id = target_user["user_id"]
    original_display_name = target_user["display_name"]

    if client == admin_client:
        updated = validate_response(
            test_response=await client.patch(
                f"/api/users/{target_user_id}",
                json={"display_name": "Admin Updated Name"},
            ),
            expected_model=UserModel,
            expected_status_code=200,
        )
        assert updated.json()["display_name"] == "Admin Updated Name"

        validate_response(
            test_response=await client.patch(
                f"/api/users/{target_user_id}",
                json={"display_name": original_display_name},
            ),
            expected_model=UserModel,
            expected_status_code=200,
        )

        # Non-UUID4 string: 422 (UUID validation fires before auth)
        validate_response(
            test_response=await client.patch(
                "/api/users/invalid-user-id",
                json={"display_name": "Should Fail"},
            ),
            expected_error_code="INVALID_UUID_ERROR",
            expected_status_code=422,
        )
        # Valid UUID4 that does not exist: 404
        validate_response(
            test_response=await client.patch(
                "/api/users/00000000-0000-4000-8000-000000000051",
                json={"display_name": "Should Fail"},
            ),
            expected_error_code="USER_NOT_FOUND_ERROR",
            expected_status_code=404,
        )
    else:
        validate_response(
            test_response=await client.patch(
                f"/api/users/{target_user_id}",
                json={"display_name": "Should Fail"},
            ),
            expected_error_code="FORBIDDEN_ERROR",
            expected_status_code=403,
        )
        # Non-UUID4 string: 403 (permission check fires before UUID validation)
        validate_response(
            test_response=await client.patch(
                "/api/users/invalid-user-id",
                json={"display_name": "Should Fail"},
            ),
            expected_error_code="FORBIDDEN_ERROR",
            expected_status_code=403,
        )
        # Valid UUID4 that does not exist: 403 for low-privilege users (auth runs first)
        validate_response(
            test_response=await client.patch(
                "/api/users/00000000-0000-4000-8000-000000000051",
                json={"display_name": "Should Fail"},
            ),
            expected_error_code="FORBIDDEN_ERROR",
            expected_status_code=403,
        )
