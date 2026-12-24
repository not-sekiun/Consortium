import dataclasses

import pytest

from consortium.api.models.server_models import ReleaseModel, ServerConfigResponseModel
from consortium.server.models.server_models import DatabaseConfigModel
from consortium.server.services.server_config_service import ServerConfigService
from tests.api_tests.utils import validate_response

pytestmark = pytest.mark.anyio


async def test_get_server_release(client):
    validate_response(
        test_response=await client.get("/api/server/release"),
        expected_model=ReleaseModel,
        expected_status_code=200,
    )


async def test_get_server_config(client):
    """All roles can GET /api/server/config."""
    validate_response(
        test_response=await client.get("/api/server/config"),
        expected_model=ServerConfigResponseModel,
        expected_status_code=200,
    )


@pytest.mark.parametrize(
    ("database", "secret", "shown"),
    [
        (
            "postgresql+asyncpg://consortium:super-secret-db-pass@127.0.0.1:5432/consortium",
            "super-secret-db-pass",
            "postgresql+asyncpg://consortium:***@127.0.0.1:5432/consortium",
        ),
        (
            "postgresql+asyncpg://127.0.0.1/consortium?user=u&password=secret-pass",
            "secret-pass",
            "postgresql+asyncpg://127.0.0.1/consortium",
        ),
        ("not-a-valid-url://user:secret-pass@host", "secret-pass", "***"),
    ],
)
async def test_get_server_config_redacts_the_database_password(
    spectator_client, app, services, database, secret, shown
):
    # Requests read the app's services, so a copy with a config service built for this
    # database stands in for the running server's.
    config_service = ServerConfigService(
        server_config=services.server_config_service.server_config.model_copy(
            update={"database": DatabaseConfigModel(url=database)}
        )
    )
    app.state.services = dataclasses.replace(
        services, server_config_service=config_service
    )
    try:
        response = await spectator_client.get("/api/server/config")
    finally:
        app.state.services = services

    validate_response(
        test_response=response,
        expected_model=ServerConfigResponseModel,
        expected_status_code=200,
    )
    assert secret not in response.text
    assert response.json()["database"] == shown
    # Redaction must not change the live config.
    assert config_service.server_config.database.url == database
