import pytest

from consortium.api.models.enums import UserPermissions
from consortium.api.models.remote_provider_models import (
    RemoteProviderModel,
    RemoteProviderSummaryModel,
)
from consortium.server.objects.remote_provider_objects import RemoteProviderSession
from consortium.server.remote.remote_agent_template import (
    RemoteAgentTemplateRegistration,
)
from consortium.server.remote.remote_listener_template import (
    RemoteListenerTemplateRegistration,
)
from tests.api_tests.utils import validate_response

pytestmark = pytest.mark.anyio


@pytest.fixture
async def session(services, load_mock_agent_profiles):
    providers = services.remote_providers_service
    session = RemoteProviderSession(
        provider_name="build-box",
        protocol_version="1.0",
        remote_address="ipv4:127.0.0.1:53124",
    )
    providers.add_remote_provider_session(session=session)
    yield session
    if session in providers.get_all_remote_provider_sessions():
        providers.remove_remote_provider_session(session=session)


async def _get_remote_providers(client) -> list[dict]:
    return validate_response(
        test_response=await client.get("/api/remote-providers/all"),
        expected_model=list[RemoteProviderSummaryModel],
        expected_status_code=200,
    ).json()


async def _get_remote_provider(client, session) -> dict:
    return validate_response(
        test_response=await client.get(f"/api/remote-providers/{session.session_id}"),
        expected_model=RemoteProviderModel,
        expected_status_code=200,
    ).json()


async def test_a_provider_is_listed_until_it_disconnects(client, services, session):
    """All roles can GET /api/remote-providers/all."""
    (listed,) = await _get_remote_providers(client)
    # The list is a compact view of what the provider's own route returns.
    provider = await _get_remote_provider(client, session)
    assert listed.items() < provider.items()
    assert listed["session_id"] == str(session.session_id)

    services.remote_providers_service.remove_remote_provider_session(session=session)
    assert await _get_remote_providers(client) == []


async def test_a_provider_is_returned_in_full_until_it_disconnects(
    client, services, session
):
    """All roles can GET /api/remote-providers/{session_id}."""
    provider = await _get_remote_provider(client, session)
    assert provider["session_id"] == str(session.session_id)
    assert provider["provider_name"] == "build-box"
    assert provider["protocol_version"] == "1.0"
    assert provider["remote_address"] == "ipv4:127.0.0.1:53124"
    assert provider["registered_agent_templates"] == []
    assert provider["registered_listener_templates"] == []

    agent_template = services.remote_providers_service.add_remote_agent_template(
        session=session,
        registration=RemoteAgentTemplateRegistration(
            label="tests.agents.remote",
            name="Remote agent",
            description="",
            version="",
            compatible_framework_version="",
            authors=[],
            agent_type="mock_alpha",
            compatible_listener_types=[],
            options=[],
            build_steps=[],
        ),
    )
    listener_template = services.remote_providers_service.add_remote_listener_template(
        session=session,
        registration=RemoteListenerTemplateRegistration(
            label="tests.listeners.remote",
            name="Remote listener",
            description="",
            version="",
            compatible_framework_version="",
            authors=[],
            listener_type="dns",
            options=[],
        ),
    )
    session.record_contact()

    updated = await _get_remote_provider(client, session)
    assert updated["registered_agent_templates"] == [agent_template.to_json_reference()]
    assert updated["registered_listener_templates"] == [
        listener_template.to_json_reference()
    ]
    assert updated["datetime_connected"] == provider["datetime_connected"]
    assert updated["datetime_last_seen"] > provider["datetime_last_seen"]

    services.remote_providers_service.remove_remote_provider_session(session=session)
    validate_response(
        test_response=await client.get(f"/api/remote-providers/{session.session_id}"),
        expected_error_code="REMOTE_PROVIDER_NOT_FOUND_ERROR",
        expected_status_code=404,
    )


@pytest.mark.parametrize(
    ("permission", "is_list"),
    [
        (UserPermissions.READ_ALL_REMOTE_PROVIDERS, True),
        (UserPermissions.READ_REMOTE_PROVIDER_BY_SESSION_ID, False),
    ],
)
async def test_reading_remote_providers_needs_the_permission_of_the_route(
    services, session, spectator_client, role_ids, permission, is_list
):
    # Every default role has the permission, so it is taken away for the request.
    authorization_service = services.authorization_service
    role_id = role_ids["SPECTATOR"]
    role = await authorization_service.get_role_by_role_id(role_id=role_id)
    await authorization_service.update_role_by_role_id(
        role_id=role_id,
        permissions=[held for held in role.permissions if held != permission],
    )
    try:
        response = await spectator_client.get(
            f"/api/remote-providers/{'all' if is_list else session.session_id}"
        )
    finally:
        await authorization_service.update_role_by_role_id(
            role_id=role_id, permissions=role.permissions
        )

    validate_response(
        test_response=response,
        expected_error_code="FORBIDDEN_ERROR",
        expected_status_code=403,
    )
    assert session.provider_name not in response.text
