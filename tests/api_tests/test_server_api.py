import pytest

from tests.api_tests.framework_components_json_response_schemas import (
    SERVER_CONFIG_JSON_SCHEMA,
    SERVER_VERSION_JSON_SCHEMA,
)
from tests.api_tests.utils import validate_response

pytestmark = pytest.mark.anyio


async def test_get_server_release(client):
    validate_response(
        test_response=await client.get("/api/server/release"),
        expected_json_schema=SERVER_VERSION_JSON_SCHEMA,
        expected_status_code=200,
    )


async def test_get_server_config(client):
    """All roles can GET /api/server/config."""
    validate_response(
        test_response=await client.get("/api/server/config"),
        expected_json_schema=SERVER_CONFIG_JSON_SCHEMA,
        expected_status_code=200,
    )


async def test_get_server_config_redacts_database_password(
    spectator_client, app, monkeypatch
):
    secret_url = (
        "postgresql+asyncpg://consortium:super-secret-db-pass@127.0.0.1:5432/consortium"
    )
    config_service = app.state.services.server_config_service
    monkeypatch.setattr(
        config_service,
        "_server_config",
        config_service.server_config.model_copy(update={"database": secret_url}),
    )

    response = await spectator_client.get("/api/server/config")
    validate_response(
        test_response=response,
        expected_json_schema=SERVER_CONFIG_JSON_SCHEMA,
        expected_status_code=200,
    )
    assert "super-secret-db-pass" not in response.text
    assert (
        response.json()["database"]
        == "postgresql+asyncpg://consortium:***@127.0.0.1:5432/consortium"
    )
    # Must not mutate the live server config object.
    assert config_service.server_config.database == secret_url


async def test_get_server_config_redacts_malformed_database_url(
    spectator_client, app, monkeypatch
):
    malformed = "not-a-valid-url://user:secret-pass@host"
    config_service = app.state.services.server_config_service
    monkeypatch.setattr(
        config_service,
        "_server_config",
        config_service.server_config.model_copy(update={"database": malformed}),
    )

    response = await spectator_client.get("/api/server/config")
    assert response.status_code == 200
    assert "secret-pass" not in response.text
    assert response.json()["database"] == "***"
