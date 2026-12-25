import asyncio

import pytest

from consortium.api.models.task_models import TaskModel
from consortium.framework.options import ListValueOption
from tests.api_tests.utils import validate_response

pytestmark = pytest.mark.anyio


async def _submit_task(admin_client, agent_id: str, command: str) -> dict:
    response = await admin_client.post(
        f"/api/agents/{agent_id}/tasks",
        json={"command": command, "arguments": {}},
    )
    assert response.status_code == 200
    return response.json()


async def _allow_task_to_complete() -> None:
    await asyncio.sleep(0)
    await asyncio.sleep(0)


async def test_get_all_tasks_with_unknown_agent_filter_returns_empty_list(client):
    agent_id = "00000000-0000-4000-8000-000000000011"
    validate_response(
        test_response=await client.get(f"/api/tasks/all?agent_id={agent_id}"),
        expected_model=list[TaskModel],
        expected_status_code=200,
        validator_function=lambda response: response.json() == [],
    )


async def test_get_task_by_unknown_id_returns_404(client):
    task_id = "00000000-0000-4000-8000-000000000012"
    validate_response(
        test_response=await client.get(f"/api/tasks/{task_id}"),
        expected_error_code="TASK_NOT_FOUND_ERROR",
        expected_status_code=404,
    )


async def test_delete_unknown_task_returns_404(
    admin_client,
    operator_client,
    client,
):
    task_id = "00000000-0000-4000-8000-000000000013"
    if client in (admin_client, operator_client):
        validate_response(
            test_response=await client.delete(f"/api/tasks/{task_id}"),
            expected_error_code="TASK_NOT_FOUND_ERROR",
            expected_status_code=404,
        )
    else:
        validate_response(
            test_response=await client.delete(f"/api/tasks/{task_id}"),
            expected_error_code="FORBIDDEN_ERROR",
            expected_status_code=403,
        )


async def test_task_routes_reject_invalid_uuid_path_params(admin_client):
    # Only path parameters are reformatted into the friendlier INVALID_UUID_ERROR
    # shape, see the uuid_parsing branch in server_exception_handlers.
    for method, path in (
        ("GET", "/api/tasks/not-a-uuid"),
        ("DELETE", "/api/tasks/not-a-uuid"),
    ):
        validate_response(
            test_response=await admin_client.request(method, path),
            expected_error_code="INVALID_UUID_ERROR",
            expected_status_code=422,
        )


async def test_get_all_tasks_rejects_invalid_uuid_agent_id_filter(admin_client):
    # The agent ID filter is a query parameter, so it falls through to the generic
    # request validation error rather than the path-parameter UUID reformatting.
    validate_response(
        test_response=await admin_client.get("/api/tasks/all?agent_id=not-a-uuid"),
        expected_error_code="UNPROCESSABLE_ENTITY_ERROR",
        validator_function=lambda r: isinstance(
            r.json()["error"]["detail"]["validation_errors"], list
        ),
        expected_status_code=422,
    )


async def test_get_all_tasks_filters_by_agent_and_status(admin_client, mock_agent):
    agent_id = mock_agent["agent_id"]
    queued_task = await _submit_task(
        admin_client,
        agent_id=agent_id,
        command="mock_blocking_cmd",
    )
    succeeded_task = await _submit_task(
        admin_client,
        agent_id=agent_id,
        command="mock_cmd",
    )
    await _allow_task_to_complete()

    validate_response(
        test_response=await admin_client.get("/api/tasks/all"),
        expected_model=list[TaskModel],
        expected_status_code=200,
        validator_function=lambda response: {
            queued_task["task_id"],
            succeeded_task["task_id"],
        }.issubset({task["task_id"] for task in response.json()}),
    )
    validate_response(
        test_response=await admin_client.get(f"/api/tasks/all?agent_id={agent_id}"),
        expected_model=list[TaskModel],
        expected_status_code=200,
        validator_function=lambda response: (
            {task["task_id"] for task in response.json()}
            == {queued_task["task_id"], succeeded_task["task_id"]}
        ),
    )
    validate_response(
        test_response=await admin_client.get("/api/tasks/all?status=QUEUED"),
        expected_model=list[TaskModel],
        expected_status_code=200,
        validator_function=lambda response: (
            queued_task["task_id"] in {task["task_id"] for task in response.json()}
        ),
    )
    validate_response(
        test_response=await admin_client.get(
            f"/api/tasks/all?agent_id={agent_id}&status=SUCCEEDED"
        ),
        expected_model=list[TaskModel],
        expected_status_code=200,
        validator_function=lambda response: (
            {task["task_id"] for task in response.json()} == {succeeded_task["task_id"]}
        ),
    )

    await admin_client.delete(f"/api/tasks/{queued_task['task_id']}")
    await admin_client.delete(f"/api/tasks/{succeeded_task['task_id']}")


async def test_get_task_by_task_id_returns_task(admin_client, mock_agent):
    task = await _submit_task(
        admin_client,
        agent_id=mock_agent["agent_id"],
        command="mock_blocking_cmd",
    )

    validate_response(
        test_response=await admin_client.get(f"/api/tasks/{task['task_id']}"),
        expected_model=TaskModel,
        expected_status_code=200,
        validator_function=lambda response: (
            response.json()["task_id"] == task["task_id"]
        ),
    )

    await admin_client.delete(f"/api/tasks/{task['task_id']}")


async def test_delete_queued_task_returns_204_and_removes_record(
    admin_client,
    mock_agent,
):
    task = await _submit_task(
        admin_client,
        agent_id=mock_agent["agent_id"],
        command="mock_blocking_cmd",
    )

    validate_response(
        test_response=await admin_client.delete(f"/api/tasks/{task['task_id']}"),
        expected_status_code=204,
    )
    validate_response(
        test_response=await admin_client.get(f"/api/tasks/{task['task_id']}"),
        expected_error_code="TASK_NOT_FOUND_ERROR",
        expected_status_code=404,
    )


async def test_concurrent_queued_deletes_do_not_return_500(
    admin_client,
    mock_agent,
):
    task = await _submit_task(
        admin_client,
        agent_id=mock_agent["agent_id"],
        command="mock_blocking_cmd",
    )

    responses = await asyncio.gather(
        admin_client.delete(f"/api/tasks/{task['task_id']}"),
        admin_client.delete(f"/api/tasks/{task['task_id']}"),
    )

    assert all(response.status_code in {204, 404} for response in responses)
    assert any(response.status_code == 204 for response in responses)
    validate_response(
        test_response=await admin_client.get(f"/api/tasks/{task['task_id']}"),
        expected_error_code="TASK_NOT_FOUND_ERROR",
        expected_status_code=404,
    )


async def test_delete_terminal_task_returns_204_and_removes_record(
    admin_client,
    mock_agent,
):
    task = await _submit_task(
        admin_client,
        agent_id=mock_agent["agent_id"],
        command="mock_cmd",
    )
    await _allow_task_to_complete()

    validate_response(
        test_response=await admin_client.delete(f"/api/tasks/{task['task_id']}"),
        expected_status_code=204,
    )
    validate_response(
        test_response=await admin_client.get(f"/api/tasks/{task['task_id']}"),
        expected_error_code="TASK_NOT_FOUND_ERROR",
        expected_status_code=404,
    )


async def test_task_remains_queryable_after_owning_agent_is_deleted(
    admin_client,
    mock_agent,
):
    agent_id = mock_agent["agent_id"]
    task = await _submit_task(
        admin_client,
        agent_id=agent_id,
        command="mock_blocking_cmd",
    )

    delete_response = await admin_client.delete(f"/api/agents/{agent_id}")
    assert delete_response.status_code == 204

    validate_response(
        test_response=await admin_client.get(f"/api/tasks/{task['task_id']}"),
        expected_model=TaskModel,
        expected_status_code=200,
        validator_function=lambda response: (
            response.json()["status"]["state"] == "ERRORED"
            and response.json()["status"]["error"] is not None
        ),
    )

    await admin_client.delete(f"/api/tasks/{task['task_id']}")


async def test_a_validating_function_cannot_change_the_default_of_an_option(
    services, mock_agent, monkeypatch
):
    def add_host(arguments):
        arguments["hosts"].append("added")

    agent = services.agents_service.get_agent_by_agent_id(
        agent_id=mock_agent["agent_id"]
    )
    capability = agent._agent_handler.capabilities["mock_cmd"]
    hosts = ListValueOption(
        name="hosts", required=False, default_value=["a"], value_type=str
    )
    monkeypatch.setattr(capability, "options", {"hosts": hosts})
    monkeypatch.setattr(capability, "validating_function", staticmethod(add_host))

    given = {"hosts": ["b"]}
    assert (await agent.submit_task("mock_cmd", given)).arguments == {
        "hosts": ["b", "added"]
    }
    assert given == {"hosts": ["b"]}
    for _ in range(2):
        task = await agent.submit_task("mock_cmd", {})
        assert task.arguments == {"hosts": ["a", "added"]}
