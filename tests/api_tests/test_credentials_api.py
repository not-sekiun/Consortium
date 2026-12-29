import pytest

from consortium.api.models.credential_models import (
    CredentialBulkIngestResultModel,
    CredentialIngestResultModel,
    CredentialModel,
    CredentialSecretModel,
    CredentialSightingModel,
)
from tests.api_tests.utils import validate_response

pytestmark = pytest.mark.anyio

_UNKNOWN_ID = "00000000-0000-4000-8000-0000000000aa"


def _body(**overrides) -> dict:
    body = {"secret": "hunter2", "secret_type": "PASSWORD"}
    body.update(overrides)
    return body


async def test_get_all_credentials_is_empty_by_default(client):
    validate_response(
        test_response=await client.get("/api/credentials"),
        expected_model=list[CredentialModel],
        expected_status_code=200,
        validator_function=lambda response: response.json() == [],
    )


async def test_create_requires_the_create_permission(
    admin_client, operator_client, spectator_client
):
    for client, allowed in (
        (admin_client, True),
        (operator_client, True),
        (spectator_client, False),
    ):
        response = await client.post("/api/credentials", json=_body())
        if allowed:
            validate_response(
                test_response=response,
                expected_model=CredentialIngestResultModel,
                expected_status_code=200,
                validator_function=lambda r: r.json()["created"] is True,
            )
            await admin_client.delete(
                f"/api/credentials/{response.json()['credential']['credential_id']}"
            )
        else:
            validate_response(
                test_response=response,
                expected_error_code="FORBIDDEN_ERROR",
                expected_status_code=403,
            )


async def test_credential_lifecycle(admin_client):
    create_response = validate_response(
        test_response=await admin_client.post(
            "/api/credentials",
            json=_body(username="root", realm="CORP", tags=["prod", "prod"]),
        ),
        expected_model=CredentialIngestResultModel,
        expected_status_code=200,
        validator_function=lambda r: r.json()["created"] is True,
    )
    credential = create_response.json()["credential"]
    credential_id = credential["credential_id"]
    assert credential["tags"] == ["prod"]
    assert credential["username"] == "root"
    assert "secret" not in credential

    # Re-ingesting the same identity merges instead of creating a duplicate.
    validate_response(
        test_response=await admin_client.post(
            "/api/credentials",
            json=_body(username="root", realm="CORP"),
        ),
        expected_status_code=200,
        validator_function=lambda r: (
            r.json()["created"] is False
            and r.json()["credential"]["credential_id"] == credential_id
        ),
    )

    validate_response(
        test_response=await admin_client.get(f"/api/credentials/{credential_id}"),
        expected_model=CredentialModel,
        expected_status_code=200,
    )
    validate_response(
        test_response=await admin_client.get("/api/credentials?realm=CORP"),
        expected_model=list[CredentialModel],
        expected_status_code=200,
        validator_function=lambda r: len(r.json()) == 1,
    )
    validate_response(
        test_response=await admin_client.get(
            f"/api/credentials/{credential_id}/secret"
        ),
        expected_model=CredentialSecretModel,
        expected_status_code=200,
        validator_function=lambda r: r.json()["secret"] == "hunter2",
    )
    validate_response(
        test_response=await admin_client.patch(
            f"/api/credentials/{credential_id}",
            json={"status": "VALID", "tags": ["validated"]},
        ),
        expected_model=CredentialModel,
        expected_status_code=200,
        validator_function=lambda r: (
            r.json()["status"] == "VALID" and r.json()["tags"] == ["validated"]
        ),
    )

    delete_response = await admin_client.delete(f"/api/credentials/{credential_id}")
    assert delete_response.status_code == 204, delete_response.text
    validate_response(
        test_response=await admin_client.get(f"/api/credentials/{credential_id}"),
        expected_error_code="CREDENTIAL_NOT_FOUND_ERROR",
        expected_status_code=404,
    )


async def test_sightings_are_recorded_for_an_attributed_credential(
    admin_client, mock_agent
):
    agent_id = mock_agent["agent_id"]
    create_response = await admin_client.post(
        "/api/credentials",
        json=_body(username="svc", agent_id=agent_id, host="DC01"),
    )
    credential_id = create_response.json()["credential"]["credential_id"]
    try:
        validate_response(
            test_response=await admin_client.get(
                f"/api/credentials/{credential_id}/sightings"
            ),
            expected_model=list[CredentialSightingModel],
            expected_status_code=200,
            validator_function=lambda r: (
                len(r.json()) == 1
                and r.json()[0]["agent"]["agent_id"] == agent_id
                and r.json()[0]["host"] == "DC01"
            ),
        )
    finally:
        await admin_client.delete(f"/api/credentials/{credential_id}")


async def test_reading_the_secret_requires_its_own_permission(
    admin_client, spectator_client
):
    create_response = await admin_client.post("/api/credentials", json=_body())
    credential_id = create_response.json()["credential"]["credential_id"]
    try:
        # The spectator can read credential metadata but not the plaintext secret, nor
        # what a weak one can be guessed from.
        validate_response(
            test_response=await spectator_client.get(
                f"/api/credentials/{credential_id}"
            ),
            expected_status_code=200,
            validator_function=lambda r: (
                not {"secret", "secret_hash", "secret_length"} & r.json().keys()
            ),
        )
        # Filtering by hash would confirm a guess, whether or not it is right.
        validate_response(
            test_response=await spectator_client.get(
                "/api/credentials", params={"secret_hash": "0" * 64}
            ),
            expected_error_code="FORBIDDEN_ERROR",
            expected_status_code=403,
        )
        validate_response(
            test_response=await spectator_client.get(
                f"/api/credentials/{credential_id}/secret"
            ),
            expected_error_code="FORBIDDEN_ERROR",
            expected_status_code=403,
        )
    finally:
        await admin_client.delete(f"/api/credentials/{credential_id}")


async def test_batch_ingest(admin_client):
    response = validate_response(
        test_response=await admin_client.post(
            "/api/credentials/batch",
            json={
                "items": [
                    _body(username="a"),
                    _body(username="b"),
                    _body(username="a"),
                ]
            },
        ),
        expected_model=CredentialBulkIngestResultModel,
        expected_status_code=200,
        validator_function=lambda r: (
            r.json()["created_count"] == 2 and r.json()["merged_count"] == 1
        ),
    )
    for credential in response.json()["credentials"]:
        await admin_client.delete(f"/api/credentials/{credential['credential_id']}")


async def test_create_rejects_empty_secret(admin_client):
    validate_response(
        test_response=await admin_client.post(
            "/api/credentials", json=_body(secret="")
        ),
        expected_error_code="EMPTY_CREDENTIAL_SECRET_ERROR",
        expected_status_code=422,
    )


async def test_create_rejects_invalid_field(admin_client):
    validate_response(
        test_response=await admin_client.post(
            "/api/credentials", json=_body(realm="corp\x01")
        ),
        expected_error_code="INVALID_CREDENTIAL_FIELD_ERROR",
        expected_status_code=422,
    )


async def test_create_rejects_unknown_agent(admin_client):
    validate_response(
        test_response=await admin_client.post(
            "/api/credentials", json=_body(agent_id=_UNKNOWN_ID)
        ),
        expected_error_code="UNKNOWN_CREDENTIAL_AGENT_ERROR",
        expected_status_code=422,
    )


async def test_list_rejects_out_of_range_pagination(admin_client):
    # An arbitrary-precision int would overflow the database driver; the bound turns it
    # into a clean 422 instead of a 500.
    huge = "999999999999999999999999999999"
    for query in (f"limit={huge}", f"offset={huge}"):
        response = await admin_client.get(f"/api/credentials?{query}")
        assert response.status_code == 422, response.text


async def test_list_rejects_nul_byte_in_filter(admin_client):
    validate_response(
        test_response=await admin_client.get(
            "/api/credentials", params={"realm": "corp\x00"}
        ),
        expected_error_code="INVALID_CREDENTIAL_FIELD_ERROR",
        expected_status_code=422,
    )


async def test_sightings_accept_a_non_v4_reference_uuid(admin_client):
    # The service stores task_id/artifact_id verbatim without a version-4 constraint, so
    # a non-v4 reference must round-trip through ingest and the sightings read.
    non_v4_task_id = "11111111-1111-1111-1111-111111111111"
    create_response = await admin_client.post(
        "/api/credentials",
        json=_body(username="legacy", task_id=non_v4_task_id),
    )
    assert create_response.status_code == 200, create_response.text
    credential_id = create_response.json()["credential"]["credential_id"]
    try:
        validate_response(
            test_response=await admin_client.get(
                f"/api/credentials/{credential_id}/sightings"
            ),
            expected_model=list[CredentialSightingModel],
            expected_status_code=200,
            validator_function=lambda r: (
                len(r.json()) == 1 and r.json()[0]["task_id"] == non_v4_task_id
            ),
        )
    finally:
        await admin_client.delete(f"/api/credentials/{credential_id}")


async def test_credential_routes_reject_invalid_uuid_path_params(admin_client):
    for method, path in (
        ("GET", "/api/credentials/not-a-uuid"),
        ("GET", "/api/credentials/not-a-uuid/secret"),
        ("GET", "/api/credentials/not-a-uuid/sightings"),
        ("PATCH", "/api/credentials/not-a-uuid"),
        ("DELETE", "/api/credentials/not-a-uuid"),
    ):
        validate_response(
            test_response=await admin_client.request(method, path, json={}),
            expected_error_code="INVALID_UUID_ERROR",
            expected_status_code=422,
        )
