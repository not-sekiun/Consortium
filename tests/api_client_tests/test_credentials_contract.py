import pytest
from pydantic import ValidationError

from consortium.api.exceptions import RestAPIOperationError
from consortium.api.models.credential_models import (
    CredentialModel,
    CredentialSecretModel,
)
from consortium.api.models.enums import CredentialStatus, CredentialType
from consortium.api.rest import RestAPI
from tests.api_client_tests.conftest import rest_api_as

pytestmark = pytest.mark.anyio


async def test_credential_lifecycle_through_the_client(admin_api: RestAPI):
    result = await admin_api.ingest_credential(
        secret="hunter2",
        secret_type=CredentialType.PASSWORD,
        username="root",
        realm="CORP",
        tags=["prod"],
    )
    assert result.created is True
    credential = result.credential
    assert isinstance(credential, CredentialModel)
    assert credential.username == "root"

    credential_id = str(credential.credential_id)
    try:
        # Re-ingesting the same identity merges rather than duplicating.
        merged = await admin_api.ingest_credential(
            secret="hunter2",
            secret_type=CredentialType.PASSWORD,
            username="root",
            realm="CORP",
        )
        assert merged.created is False
        assert merged.credential.credential_id == credential.credential_id

        fetched = await admin_api.get_credential(credential_id)
        assert fetched.credential_id == credential.credential_id

        secret = await admin_api.get_credential_secret(credential_id)
        assert isinstance(secret, CredentialSecretModel)
        assert secret.secret == "hunter2"
        assert secret.secret_length == len("hunter2")
        matching = await admin_api.get_all_credentials(secret_hash=secret.secret_hash)
        assert [c.credential_id for c in matching] == [credential.credential_id]

        listed = await admin_api.get_all_credentials(realm="CORP")
        assert [c.credential_id for c in listed] == [credential.credential_id]

        updated = await admin_api.update_credential(
            credential_id,
            status=CredentialStatus.VALID,
            tags=["validated"],
        )
        assert updated.status is CredentialStatus.VALID
        assert updated.tags == ["validated"]
    finally:
        await admin_api.delete_credential(credential_id)

    with pytest.raises(RestAPIOperationError) as exc_info:
        await admin_api.get_credential(credential_id)
    assert exc_info.value.status_code == 404


async def test_batch_ingest_through_the_client(admin_api: RestAPI):
    def item(username: str) -> dict:
        return {
            "secret": "hunter2",
            "secret_type": "PASSWORD",
            "username": username,
        }

    result = await admin_api.ingest_credentials(items=[item("a"), item("b"), item("a")])
    assert result.created_count == 2
    assert result.merged_count == 1
    try:
        # The two duplicate "a" items collapse into one stored credential.
        assert {c.username for c in result.credentials} == {"a", "b"}
    finally:
        for credential in result.credentials:
            await admin_api.delete_credential(str(credential.credential_id))


async def test_empty_secret_is_rejected_by_the_client(admin_api: RestAPI):
    with pytest.raises(RestAPIOperationError) as exc_info:
        await admin_api.ingest_credential(
            secret="", secret_type=CredentialType.PASSWORD
        )
    assert exc_info.value.status_code == 422


def test_a_malformed_secret_response_does_not_show_the_secret():
    with pytest.raises(ValidationError) as exc_info:
        CredentialSecretModel.model_validate({"secret": "hunter2"})
    assert "hunter2" not in str(exc_info.value)


async def test_spectator_cannot_read_a_secret(admin_api: RestAPI, server_port: int):
    result = await admin_api.ingest_credential(
        secret="hunter2", secret_type=CredentialType.PASSWORD, username="svc"
    )
    credential_id = str(result.credential.credential_id)
    try:
        async with rest_api_as(server_port, "spectator") as spectator_api:
            # A spectator may read metadata but not the plaintext secret.
            assert (await spectator_api.get_credential(credential_id)).username == "svc"
            with pytest.raises(RestAPIOperationError) as exc_info:
                await spectator_api.get_credential_secret(credential_id)
            assert exc_info.value.status_code == 403
    finally:
        await admin_api.delete_credential(credential_id)
