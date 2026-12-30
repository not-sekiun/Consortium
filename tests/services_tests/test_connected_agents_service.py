import inspect
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from consortium.framework.agents.agent_message_models import TaskOutputMessageModel
from consortium.framework.service_exceptions.agents_service_exceptions import (
    AgentNotFoundError,
)
from consortium.server.services.connected_agents_service import ConnectedAgentsService

pytestmark = pytest.mark.anyio

# ConnectedAgentsService is the view of the agents service a listener is given: every
# agent operation is scoped to the agents connected through that listener. The agents
# service behind it is a stand-in, so these tests check the scoping, not the agents.

_TASK_ID = uuid.uuid4()
_OUTPUT = TaskOutputMessageModel(task_id=_TASK_ID, success=True, message="done")

# (method, extra arguments, the agents service method it forwards to, or None when the
# method only returns the agent)
_SCOPED_METHODS = [
    ("get", {}, None),
    ("deregister", {}, "deregister"),
    ("check_in", {}, "check_in"),
    (
        "get_next_task_message",
        {"task_id": _TASK_ID, "timeout": 1.0},
        "get_next_task_message",
    ),
    (
        "get_next_task_message_sequential",
        {"timeout": None},
        "get_next_task_message_sequential",
    ),
    ("get_next_task_message_any", {"timeout": 0}, "get_next_task_message_any"),
    (
        "submit_task_message",
        {"task_output_message": _OUTPUT},
        "submit_task_message",
    ),
]


@pytest.fixture
def listener_id():
    return uuid.uuid4()


@pytest.fixture
def agents_service():
    service = MagicMock()
    for name in (
        "register",
        "deregister",
        "get_next_task_message",
        "get_next_task_message_sequential",
        "get_next_task_message_any",
        "submit_task_message",
    ):
        setattr(service, name, AsyncMock(return_value=f"{name} result"))
    return service


@pytest.fixture
def service(listener_id, agents_service):
    return ConnectedAgentsService(
        listener=SimpleNamespace(listener_id=listener_id),
        agents_service=agents_service,
    )


def _agent(listener_id):
    agent = MagicMock(agent_id=uuid.uuid4())
    agent.connected_listener = (
        None if listener_id is None else SimpleNamespace(listener_id=listener_id)
    )
    return agent


async def _call(service, method, **kwargs):
    result = getattr(service, method)(**kwargs)
    return await result if inspect.isawaitable(result) else result


@pytest.mark.parametrize(("method", "arguments", "forwards_to"), _SCOPED_METHODS)
async def test_operations_on_this_listeners_agents_are_forwarded(
    service, agents_service, listener_id, method, arguments, forwards_to
):
    agent = _agent(listener_id)
    agents_service.get.return_value = agent

    result = await _call(service, method, agent_id=agent.agent_id, **arguments)

    if forwards_to is None:
        assert result is agent
    else:
        getattr(agents_service, forwards_to).assert_called_once_with(
            agent_id=agent.agent_id, **arguments
        )


@pytest.mark.parametrize(("method", "arguments", "forwards_to"), _SCOPED_METHODS)
@pytest.mark.parametrize("connected_to", ["other listener", "no listener"])
async def test_operations_on_other_agents_are_refused_as_not_found(
    service, agents_service, method, arguments, forwards_to, connected_to
):
    agent = _agent(uuid.uuid4() if connected_to == "other listener" else None)
    agents_service.get.return_value = agent

    with pytest.raises(AgentNotFoundError):
        await _call(service, method, agent_id=agent.agent_id, **arguments)

    if forwards_to is not None:
        getattr(agents_service, forwards_to).assert_not_called()


# Which agents match is the agents service's to decide, and is tested there.
def test_get_all_asks_for_this_listeners_agents_with_the_parameters_given(
    service, agents_service, listener_id
):
    parameters = {
        "agent_type": "mock_alpha",
        "status": "ACTIVE",
        "ids": [uuid.uuid4()],
        "id_prefix": "3fa8",
        "search": "dc01",
        "sort": "-name",
        "limit": 5,
        "offset": 1,
    }

    assert service.get_all(**parameters) is agents_service.get_all.return_value

    agents_service.get_all.assert_called_once_with(
        listener_id=listener_id, **parameters
    )


async def test_agents_register_through_this_listener(
    service, agents_service, listener_id
):
    result = await service.register(agent_type="mock_alpha", hostname="host-1")

    kwargs = agents_service.register.call_args.kwargs
    assert (kwargs["listener_id"], kwargs["agent_type"], kwargs["hostname"]) == (
        listener_id,
        "mock_alpha",
        "host-1",
    )
    assert result is agents_service.register.return_value


async def test_task_output_can_be_given_as_fields(service, agents_service, listener_id):
    agent = _agent(listener_id)
    agents_service.get.return_value = agent

    await service.submit_task_message(
        agent_id=agent.agent_id,
        task_id=_TASK_ID,
        success=True,
        message="done",
        data={"key": "val"},
    )

    # Output checks the agent in.
    agents_service.check_in.assert_called_with(agent_id=agent.agent_id)
    sent = agents_service.submit_task_message.call_args.kwargs["task_output_message"]
    assert (sent.task_id, sent.success, sent.message, sent.data) == (
        _TASK_ID,
        True,
        "done",
        {"key": "val"},
    )

    with pytest.raises(ValueError):
        await service.submit_task_message(agent_id=agent.agent_id)


@pytest.mark.parametrize("delivered", [True, False])
async def test_submit_task_message_returns_delivery_status_and_checks_in(
    service, agents_service, listener_id, delivered
):
    agent = _agent(listener_id)
    agents_service.get.return_value = agent
    agents_service.submit_task_message.return_value = delivered

    result = await service.submit_task_message(
        agent_id=agent.agent_id, task_output_message=_OUTPUT
    )

    assert result is delivered
    agents_service.check_in.assert_called_once_with(agent_id=agent.agent_id)
    agents_service.submit_task_message.assert_called_once_with(
        agent_id=agent.agent_id, task_output_message=_OUTPUT
    )


async def test_a_result_given_as_fields_is_cleaned_like_a_whole_message(
    service, agents_service, listener_id
):
    agents_service.get.return_value = _agent(listener_id)

    await service.submit_task_message(
        agent_id=uuid.uuid4(),
        task_id=_TASK_ID,
        success=True,
        data={"name": "caf\udce9.txt"},
        payload=b"content",
    )

    [call] = agents_service.submit_task_message.call_args_list
    output = call.kwargs["task_output_message"]
    assert output.task_id == _TASK_ID
    assert output.data == {"name": "caf?.txt"}
    assert await output.payload.read() == b"content"
