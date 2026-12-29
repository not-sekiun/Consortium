import pytest

from consortium.api.models.agent_models import AgentModel
from consortium.api.models.channel_models import ChannelModel
from consortium.api.models.task_models import TaskModel
from consortium.framework.agents.agent_message_models import RegistrationMessageModel
from consortium.framework.channels import CHANNEL_BUFFER_MEMORY_LIMIT
from consortium.framework.object_exceptions.agent_object_exceptions import (
    AgentTypeResolutionError,
)
from tests.api_tests.utils import validate_response

pytestmark = pytest.mark.anyio


# ---------------------------------------------------------------------------
# Tests that require no connected agents
# ---------------------------------------------------------------------------


async def test_get_all_agents_returns_empty_list(client):
    """GET /api/agents returns empty list when no agents are connected."""
    validate_response(
        test_response=await client.get("/api/agents"),
        expected_model=list[AgentModel],
        expected_status_code=200,
        validator_function=lambda r: r.json() == [],
    )


async def test_get_agent_by_invalid_id_returns_404(client):
    """GET /api/agents/{id} with unknown valid UUID4 returns 404 for all roles."""
    fake_uuid = "00000000-0000-4000-8000-000000000010"
    validate_response(
        test_response=await client.get(f"/api/agents/{fake_uuid}"),
        expected_error_code="AGENT_NOT_FOUND_ERROR",
        expected_status_code=404,
    )


async def test_update_agent_requires_admin_or_operator(
    admin_client, operator_client, client
):
    """PATCH /api/agents/{id} returns 403 for spectators, 404 for admin/operator."""
    fake_uuid = "00000000-0000-4000-8000-000000000013"
    if client in (admin_client, operator_client):
        validate_response(
            test_response=await client.patch(
                f"/api/agents/{fake_uuid}",
                json={"name": "new-name"},
            ),
            expected_error_code="AGENT_NOT_FOUND_ERROR",
            expected_status_code=404,
        )
    else:
        validate_response(
            test_response=await client.patch(
                f"/api/agents/{fake_uuid}",
                json={"name": "new-name"},
            ),
            expected_error_code="FORBIDDEN_ERROR",
            expected_status_code=403,
        )


async def test_task_agent_requires_admin_or_operator(
    admin_client, operator_client, client
):
    """POST /api/agents/{id}/tasks returns 403 for spectators, 404 for admin/operator."""
    fake_uuid = "00000000-0000-4000-8000-000000000014"
    if client in (admin_client, operator_client):
        validate_response(
            test_response=await client.post(
                f"/api/agents/{fake_uuid}/tasks",
                json={"command": "shell", "arguments": {}},
            ),
            expected_error_code="AGENT_NOT_FOUND_ERROR",
            expected_status_code=404,
        )
    else:
        validate_response(
            test_response=await client.post(
                f"/api/agents/{fake_uuid}/tasks",
                json={"command": "shell", "arguments": {}},
            ),
            expected_error_code="FORBIDDEN_ERROR",
            expected_status_code=403,
        )


# ---------------------------------------------------------------------------
# Tests that require a connected mock agent
# ---------------------------------------------------------------------------


async def test_get_all_agents_returns_connected_agent(admin_client, mock_agent):
    """GET /api/agents lists the registered mock agent."""
    agent_id = mock_agent["agent_id"]
    validate_response(
        test_response=await admin_client.get("/api/agents"),
        expected_model=list[AgentModel],
        expected_status_code=200,
        validator_function=lambda r: any(a["agent_id"] == agent_id for a in r.json()),
    )


async def test_get_agent_by_id_returns_agent(admin_client, mock_agent):
    """GET /api/agents/{agent_id} returns the agent details including capability OPSEC."""
    agent_id = mock_agent["agent_id"]
    response = await admin_client.get(f"/api/agents/{agent_id}")
    validate_response(
        test_response=response,
        expected_model=AgentModel,
        expected_status_code=200,
        validator_function=lambda r: r.json()["agent_id"] == agent_id,
    )
    capabilities = response.json()["capabilities"]
    mock_cmd_opsec = capabilities["mock_cmd"]["opsec_level"]
    assert mock_cmd_opsec["level"] == "SILENT"
    assert mock_cmd_opsec["description"]
    assert (
        mock_cmd_opsec["reason"]
        == "No-op test capability with no host or network activity."
    )
    assert capabilities["mock_blocking_cmd"]["opsec_level"] is None


async def test_an_agent_whose_type_no_loaded_handler_owns_is_not_registered(
    services, mock_agent
):
    agents = services.agents.get_all()

    with pytest.raises(AgentTypeResolutionError, match="'unowned_type'"):
        await services.agents.register(
            listener_id=mock_agent["listener_id"],
            registration_message=RegistrationMessageModel(agent_type="unowned_type"),
        )

    assert services.agents.get_all() == agents


async def test_an_agent_registered_by_payload_id_gets_the_payloads_agent_type(
    admin_client, services, mock_agent, mock_agent_template_ids
):
    payload = await services.payloads.create_file(
        agent_template_id=mock_agent_template_ids[0],
        build_parameters={},
        content=b"payload content",
    )
    agent = await services.agents.register(
        listener_id=mock_agent["listener_id"],
        registration_message=RegistrationMessageModel(payload_id=payload.resource_id),
    )
    try:
        by_payload_id = await admin_client.get(f"/api/agents/{agent.agent_id}")
        by_agent_type = await admin_client.get(f"/api/agents/{mock_agent['agent_id']}")
        assert by_payload_id.json()["agent_type"] == by_agent_type.json()["agent_type"]
        response = await admin_client.post(
            f"/api/agents/{agent.agent_id}/tasks",
            json={"command": "mock_cmd", "arguments": {}},
        )
        assert response.status_code == 201, response.text
    finally:
        await services.agents.deregister(agent_id=agent.agent_id)
        await services.payloads.delete(resource_id=payload.resource_id)


async def test_task_agent_returns_task_model(admin_client, mock_agent):
    """POST /api/agents/{agent_id}/tasks with mock_cmd returns a valid AgentTaskModel."""
    agent_id = mock_agent["agent_id"]
    validate_response(
        test_response=await admin_client.post(
            f"/api/agents/{agent_id}/tasks",
            json={"command": "mock_cmd", "arguments": {}},
        ),
        expected_model=TaskModel,
        expected_status_code=201,
        validator_function=lambda r: r.json()["command"] == "mock_cmd",
    )


async def test_a_task_and_its_capability_publish_their_channels(
    admin_client, mock_agent
):
    agent_id = mock_agent["agent_id"]

    agent = validate_response(
        test_response=await admin_client.get(f"/api/agents/{agent_id}"),
        expected_model=AgentModel,
        expected_status_code=200,
    ).json()
    task = validate_response(
        test_response=await admin_client.post(
            f"/api/agents/{agent_id}/tasks",
            json={"command": "mock_streaming_cmd", "arguments": {}},
        ),
        expected_model=TaskModel,
        expected_status_code=201,
    ).json()

    assert agent["capabilities"]["mock_streaming_cmd"]["channels"] == {
        "stdout": {
            "name": "stdout",
            "direction": "OUTPUT",
            "content_type": "TEXT",
            "capacity": CHANNEL_BUFFER_MEMORY_LIMIT,
            "delivery": "RELIABLE",
        }
    }
    stdout = task["channels"]["stdout"]
    assert stdout["direction"] == "OUTPUT"
    assert stdout["content_type"] == "TEXT"
    validate_response(
        test_response=await admin_client.get(
            f"/api/ws/channels/{stdout['channel_id']}"
        ),
        expected_model=ChannelModel,
        expected_status_code=200,
    )
    validate_response(
        test_response=await admin_client.get(f"/api/tasks/{task['task_id']}"),
        expected_model=TaskModel,
        expected_status_code=200,
        validator_function=lambda r: r.json()["channels"] == task["channels"],
    )


async def test_task_agent_with_unknown_capability_returns_422(admin_client, mock_agent):
    """POST /api/agents/{agent_id}/tasks with an unregistered command returns 422."""
    agent_id = mock_agent["agent_id"]
    validate_response(
        test_response=await admin_client.post(
            f"/api/agents/{agent_id}/tasks",
            json={"command": "nonexistent_cmd", "arguments": {}},
        ),
        expected_error_code="AGENT_CAPABILITY_NOT_FOUND_ERROR",
        expected_status_code=422,
    )


async def test_task_agent_refuses_a_list_of_arguments(admin_client, mock_agent):
    agent_id = mock_agent["agent_id"]
    validate_response(
        test_response=await admin_client.post(
            f"/api/agents/{agent_id}/tasks",
            json={"command": "mock_cmd", "arguments": []},
        ),
        expected_status_code=422,
    )


async def test_update_agent_name_and_description(admin_client, mock_agent):
    agent_id = mock_agent["agent_id"]
    for update in ({"name": "updated-name"}, {"description": "updated description"}):
        validate_response(
            test_response=await admin_client.patch(
                f"/api/agents/{agent_id}", json=update
            ),
            expected_model=AgentModel,
            expected_status_code=200,
            validator_function=lambda r, u=update: r.json().items() >= u.items(),
        )


async def test_agent_supported_capabilities_subset_routing_and_invalid_logging(
    admin_client, services, mock_agent
):
    from loguru import logger

    logged_warnings: list[str] = []
    sink_id = logger.add(
        lambda msg: logged_warnings.append(str(msg)),
        level="WARNING",
    )
    agent_type = services.agents.get(mock_agent["agent_id"]).agent_type
    try:
        agent = await services.agents.register(
            listener_id=mock_agent["listener_id"],
            registration_message=RegistrationMessageModel(
                agent_type=agent_type,
                supported_capabilities=["mock_cmd", "bogus_cap", "another_invalid"],
            ),
        )
    finally:
        logger.remove(sink_id)

    try:
        assert agent.supported_capabilities == frozenset({"mock_cmd"})
        assert any(
            "another_invalid" in entry and "bogus_cap" in entry
            for entry in logged_warnings
        )

        # GET /api/agents/{id} exposes full capabilities catalog + resolved supported subset.
        response = await admin_client.get(f"/api/agents/{agent.agent_id}")
        validate_response(
            test_response=response,
            expected_model=AgentModel,
            expected_status_code=200,
        )
        body = response.json()
        assert "mock_cmd" in body["capabilities"]
        assert "mock_blocking_cmd" in body["capabilities"]
        assert body["supported_capabilities"] == ["mock_cmd"]

        # Loaded capability succeeds.
        ok = await admin_client.post(
            f"/api/agents/{agent.agent_id}/tasks",
            json={"command": "mock_cmd", "arguments": {}},
        )
        assert ok.status_code == 201, ok.text

        # Capability on agent_type but not loaded on this agent is denied with 422.
        validate_response(
            test_response=await admin_client.post(
                f"/api/agents/{agent.agent_id}/tasks",
                json={"command": "mock_blocking_cmd", "arguments": {}},
            ),
            expected_error_code="AGENT_CAPABILITY_NOT_SUPPORTED_ERROR",
            expected_status_code=422,
        )

        # Capability not on agent_type at all still returns NOT_FOUND.
        validate_response(
            test_response=await admin_client.post(
                f"/api/agents/{agent.agent_id}/tasks",
                json={"command": "totally_unknown_cmd", "arguments": {}},
            ),
            expected_error_code="AGENT_CAPABILITY_NOT_FOUND_ERROR",
            expected_status_code=422,
        )
    finally:
        await services.agents.deregister(agent_id=agent.agent_id)


async def test_agent_with_empty_supported_capabilities_denies_all_tasking(
    admin_client, services, mock_agent
):
    agent_type = services.agents.get(mock_agent["agent_id"]).agent_type
    agent = await services.agents.register(
        listener_id=mock_agent["listener_id"],
        registration_message=RegistrationMessageModel(
            agent_type=agent_type,
            supported_capabilities=[],
        ),
    )
    try:
        assert agent.supported_capabilities == frozenset()
        validate_response(
            test_response=await admin_client.post(
                f"/api/agents/{agent.agent_id}/tasks",
                json={"command": "mock_cmd", "arguments": {}},
            ),
            expected_error_code="AGENT_CAPABILITY_NOT_SUPPORTED_ERROR",
            expected_status_code=422,
        )
    finally:
        await services.agents.deregister(agent_id=agent.agent_id)
