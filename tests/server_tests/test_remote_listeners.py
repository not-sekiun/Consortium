import asyncio
import hashlib
import io
import json
import threading
import zipfile

import grpc
import pytest

from consortium.api.models.enums import (
    AgentStatus,
    EventType,
    StageSourceType,
    State,
    TaskState,
)
from consortium.api.models.listener_models import ListenerModel
from consortium.api.models.listener_template_models import ListenerTemplateModel
from consortium.framework.agents import (
    AgentLifecycleEvent,
    AgentRegistrationDeniedError as SignalAgentRegistrationDeniedError,
    BaseAgentHandler,
    BaseAgentHook,
)
from consortium.framework.framework_exceptions.listener_templates_framework_exceptions import (
    MissingRequiredListenerTemplateOptionError,
)
from consortium.framework.framework_exceptions.listeners_framework_exceptions import (
    ListenerStartError,
    ListenerStopError,
)
from consortium.framework.object_exceptions.repository_object_exceptions import (
    RepositoryResourceFileSystemError,
)
from consortium.framework.service_exceptions.staging_service_exceptions import (
    StagingDatabaseError,
)
from consortium.server.grpc.generated import (
    provider_pb2 as pb2,
    provider_pb2_grpc as pb2_grpc,
)
from consortium.server.remote import remote_listener
from consortium.server.services import staging_service as staging_module
from tests.server_tests.conftest import (
    AGENT_TYPE,
    HANDLER_LABEL,
    LARGE_INTEGER,
    TASK_PAYLOAD,
    Provider,
)

pytestmark = pytest.mark.anyio

LABEL = "tests.listeners.remote"
ENDPOINT = "dns://ns.example.com"
MAX_PAYLOAD_BYTES = 2 * 1024 * 1024
UNKNOWN_ID = "00000000-0000-4000-8000-000000000001"


@pytest.fixture(scope="module")
def anyio_backend():
    return "asyncio"


# See test_grpc_server.py.
@pytest.fixture(scope="module", autouse=True)
async def event_loop_of_module(anyio_backend):
    yield


DOMAIN = pb2.OptionSpec(
    name="domain",
    required=True,
    single_value=pb2.SingleValueOption(
        constraints=pb2.PrimitiveConstraints(value_type=pb2.VALUE_TYPE_STRING)
    ),
)
TTL = pb2.OptionSpec(
    name="ttl",
    single_value=pb2.SingleValueOption(
        default_value=pb2.Primitive(integer_value=60),
        constraints=pb2.PrimitiveConstraints(value_type=pb2.VALUE_TYPE_INTEGER),
    ),
)


class _Provider(Provider):
    def __init__(self, channel: grpc.aio.Channel):
        super().__init__(channel=channel)
        self.bridge = pb2_grpc.ListenerBridgeStub(channel)

    async def register(self, **fields) -> pb2.RegisterListenerTemplateAck:
        await self.send(
            register_listener_template=pb2.RegisterListenerTemplate(
                **{
                    "label": LABEL,
                    "name": "Remote DNS",
                    "version": "1.2.0",
                    "compatible_framework_version": ">=0.1.0a1",
                    "authors": ["someone"],
                    "listener_type": "dns",
                    "options": [DOMAIN, TTL],
                    **fields,
                }
            )
        )
        return await self.receive("register_listener_template_ack")

    async def register_agent(self, run_id: str, **fields) -> str:
        message = {"agent_type": AGENT_TYPE, **fields}
        response = await self.bridge.RegisterAgent(
            pb2.RegisterAgentRequest(
                run_id=run_id, message_json=json.dumps(message).encode()
            )
        )
        return response.agent_id

    # The message for an agent and the payload that came with it, or None.
    async def get_task(self, run_id: str, agent_id: str, timeout_seconds: float = 0):
        parts = [
            part
            async for part in self.bridge.GetNextTaskMessage(
                pb2.GetNextTaskMessageRequest(
                    run_id=run_id, agent_id=agent_id, timeout_seconds=timeout_seconds
                )
            )
        ]
        if not parts:
            return None
        header = parts[0].header
        content = b"".join(part.chunk for part in parts[1:])
        return (
            json.loads(header.message_json),
            content if header.HasField("payload") else None,
        )

    def submit(self, run_id: str, agent_id: str, message: dict, *chunks, **header):
        return self.bridge.SubmitTaskMessage(
            iter(
                [
                    pb2.SubmitTaskMessageRequest(
                        header=pb2.SubmitTaskMessageHeader(
                            run_id=run_id,
                            agent_id=agent_id,
                            message_json=json.dumps(message).encode(),
                            **header,
                        )
                    ),
                    *(pb2.SubmitTaskMessageRequest(chunk=chunk) for chunk in chunks),
                ]
            )
        )

    async def consume_stage(
        self,
        run_id: str,
        identifier: str,
        metadata: bytes | dict | None = None,
    ):
        metadata_bytes = (
            json.dumps(metadata).encode()
            if isinstance(metadata, dict)
            else (metadata or b"")
        )
        parts = [
            part
            async for part in self.bridge.ConsumeStage(
                pb2.ConsumeStageRequest(
                    run_id=run_id,
                    identifier=identifier,
                    metadata_json=metadata_bytes,
                )
            )
        ]
        assert parts and parts[0].WhichOneof("part") == "header"
        chunks = [part.chunk for part in parts[1:]]
        return parts[0].header, chunks


@pytest.fixture
async def connect_provider(start_server, open_channel):
    _, port = await start_server(max_payload_bytes=MAX_PAYLOAD_BYTES)

    async def connect_one() -> _Provider:
        provider = _Provider(channel=await open_channel(port))
        await provider.say_hello()
        return provider

    return connect_one


@pytest.fixture
async def provider(connect_provider):
    provider = await connect_provider()
    assert (await provider.register()).accepted
    return provider


@pytest.fixture
def templates(server_services):
    return server_services.listener_templates


@pytest.fixture
def listeners(server_services):
    return server_services.listeners


@pytest.fixture
def agents(server_services):
    return server_services.agents


@pytest.fixture
async def listener(anyio_backend, listeners, templates, provider):
    return listeners.create(
        listener_template_id=templates.get_by_label(label=LABEL).listener_template_id,
        parameters={"domain": "example.com"},
    )


def _start(listeners, listener) -> asyncio.Task:
    return asyncio.create_task(
        listeners.start(listener_id=listener.listener_id, blocking=True)
    )


async def _start_run(listeners, listener, provider) -> str:
    starting = _start(listeners, listener)
    run_id = (await provider.receive("start_listener")).run_id
    await provider.send(
        start_listener_ack=pb2.StartListenerAck(
            run_id=run_id, accepted=True, endpoint=ENDPOINT
        )
    )
    await starting
    return run_id


@pytest.fixture
async def run_id(listeners, listener, provider):
    return await _start_run(listeners, listener, provider)


async def _wait_for_end(listener) -> None:
    async with asyncio.timeout(5):
        await listener.wait_until_stopped()


async def _assert_refused(call, code: grpc.StatusCode) -> None:
    with pytest.raises(grpc.aio.AioRpcError) as exc_info:
        await call
    assert exc_info.value.code() == code


# ---- Templates ----


async def test_a_registered_template_is_like_a_local_one(
    provider, templates, listener, server_services
):
    (template,) = templates.get_all()
    assert templates.get(listener_template_id=template.listener_template_id) is template
    model = ListenerTemplateModel(**template.to_json())
    assert (model.label, model.name, model.version) == (LABEL, "Remote DNS", "1.2.0")
    assert model.listener_type == "dns"
    assert set(model.options) == {"domain", "ttl"}

    created = ListenerModel(**listener.to_json())
    assert created.parameters == {"domain": "example.com", "ttl": 60}
    assert created.creating_listener_template.label == LABEL
    assert created.status.state is State.INITIALIZED

    await provider.send(
        unregister_listener_template=pb2.UnregisterListenerTemplate(label=LABEL)
    )
    # Unregistering what is not there is ignored, and the connection goes on.
    await provider.send(
        unregister_listener_template=pb2.UnregisterListenerTemplate(label=LABEL)
    )
    assert (await provider.register()).accepted
    (registered_again,) = templates.get_all()
    assert registered_again is not template


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({"label": "not a label"}, "not a label"),
        ({"label": HANDLER_LABEL}, "in use"),
        ({"label": LABEL}, "in use"),
        ({"version": "one"}, "one"),
        ({"compatible_framework_version": ">=99"}, "99"),
        ({"listener_type": ""}, "listener type"),
        ({"options": [DOMAIN, DOMAIN]}, "option"),
        ({"options": [pb2.OptionSpec(name="typeless")]}, "typeless"),
    ],
)
async def test_a_bad_template_is_refused(provider, templates, fields, message):
    result = await provider.register(**{"label": "tests.listeners.other", **fields})

    assert not result.accepted
    assert message in result.error_message
    assert len(templates.get_all()) == 1


async def test_options_are_checked_when_a_listener_is_created(
    provider, listeners, templates
):
    (template,) = templates.get_all()
    with pytest.raises(MissingRequiredListenerTemplateOptionError):
        listeners.create(
            listener_template_id=template.listener_template_id, parameters={}
        )
    assert listeners.get_all() == []


# ---- Runs ----


async def test_a_listener_runs_until_it_is_stopped(
    provider, listeners, listener, agents
):
    starting = _start(listeners, listener)
    start = await provider.receive("start_listener")
    assert start.template_label == LABEL
    assert start.parameters["domain"].primitive.string_value == "example.com"
    assert start.parameters["ttl"].primitive.integer_value == 60
    assert listener.status.state is State.STARTED
    # Bridge calls are refused until the listener is actually running.
    await _assert_refused(
        provider.register_agent(start.run_id), grpc.StatusCode.PERMISSION_DENIED
    )
    assert agents.get_all() == []
    await provider.send(
        start_listener_ack=pb2.StartListenerAck(
            run_id=start.run_id, accepted=True, endpoint=ENDPOINT
        )
    )
    await starting
    assert listener.status.state is State.RUNNING
    assert listener.endpoint == ENDPOINT

    stopping = asyncio.create_task(listeners.stop(listener_id=listener.listener_id))
    assert (await provider.receive("stop_listener")).run_id == start.run_id
    await provider.send(
        stop_listener_ack=pb2.StopListenerAck(
            run_id=start.run_id, accepted=False, error_message="Agents are waiting."
        )
    )
    with pytest.raises(ListenerStopError, match="Agents are waiting"):
        await stopping
    assert listener.status.state is State.RUNNING

    stopping = asyncio.create_task(listeners.stop(listener_id=listener.listener_id))
    await provider.receive("stop_listener")
    await provider.send(
        stop_listener_ack=pb2.StopListenerAck(run_id=start.run_id, accepted=True)
    )
    await stopping
    assert listener.status.state is State.STOPPED

    assert await _start_run(listeners, listener, provider) != start.run_id


async def test_a_provider_can_refuse_a_start(provider, listeners, listener):
    starting = _start(listeners, listener)
    run_id = (await provider.receive("start_listener")).run_id
    await provider.send(
        start_listener_ack=pb2.StartListenerAck(
            run_id=run_id, accepted=False, error_message="The port is taken."
        )
    )

    with pytest.raises(ListenerStartError, match="The port is taken"):
        await starting
    await _assert_refused(
        provider.register_agent(run_id), grpc.StatusCode.PERMISSION_DENIED
    )


async def test_a_start_that_is_not_answered_is_cancelled(
    provider, listeners, listener, monkeypatch
):
    monkeypatch.setattr(remote_listener, "_START_ANSWER_TIMEOUT_SECONDS", 0.1)
    starting = _start(listeners, listener)
    run_id = (await provider.receive("start_listener")).run_id

    with pytest.raises(ListenerStartError, match="did not answer"):
        await starting
    assert (await provider.receive("cancel_listener")).run_id == run_id


async def test_a_parameter_that_cannot_be_sent_fails_the_start(
    provider, listeners, listener
):
    listeners.update(listener_id=listener.listener_id, parameters={"ttl": 2**70})
    with pytest.raises(ListenerStartError, match="cannot be sent"):
        await _start(listeners, listener)

    # Other commands still reach the provider.
    listeners.update(listener_id=listener.listener_id, parameters={"ttl": 5})
    await _start_run(listeners, listener, provider)


async def test_a_listener_cannot_upload_a_payload(provider, run_id):
    header = pb2.UploadPayloadHeader(run_id=run_id)
    await _assert_refused(
        pb2_grpc.AgentGeneratorBridgeStub(provider.channel).UploadPayload(
            iter([pb2.UploadPayloadRequest(header=header)])
        ),
        grpc.StatusCode.PERMISSION_DENIED,
    )


async def test_a_cancelled_listener_is_cancelled_at_the_provider(
    provider, listeners, listener, run_id
):
    await listeners.cancel(listener_id=listener.listener_id)

    assert (await provider.receive("cancel_listener")).run_id == run_id
    assert listener.status.state is State.CANCELLED
    await _assert_refused(
        provider.register_agent(run_id), grpc.StatusCode.PERMISSION_DENIED
    )


@pytest.mark.parametrize(
    ("result", "state"),
    [
        ({"success": True}, State.COMPLETED),
        ({"success": False, "error_message": "The socket broke."}, State.ERRORED),
    ],
)
async def test_a_listener_can_end_by_itself(provider, listener, run_id, result, state):
    await provider.send(
        listener_log_entry=pb2.ListenerLogEntry(
            run_id=run_id, type=pb2.LOG_ENTRY_TYPE_WARNING, message="Closing soon."
        )
    )
    await provider.send(listener_finished=pb2.ListenerFinished(run_id=run_id, **result))
    await _wait_for_end(listener)

    assert listener.status.state is state
    log = json.dumps(listener.to_json()["event_log"])
    assert "Closing soon." in log
    assert ("The socket broke." in log) is (state is State.ERRORED)


# ---- Agents ----


async def test_an_agent_registers_and_exchanges_a_task(
    provider, server_services, agents, listener, run_id
):
    agent_id = await provider.register_agent(
        run_id, hostname="WS-1", remote_ip="203.0.113.7", endpoint="203.0.113.7"
    )
    agent = agents.get(agent_id=agent_id)
    assert agent.connected_listener is listener
    assert (agent.hostname, agent.remote_ip) == ("WS-1", "203.0.113.7")
    assert ListenerModel(**listener.to_json()).connected_agents[0].name == agent.name

    assert await provider.get_task(run_id, agent_id) is None

    # The provider can wait for a task instead of polling. Wait until the call
    # has checked the agent in before queueing the task, so the wait is exercised.
    checked_in = agent.datetime_last_checked_in
    waiting = asyncio.create_task(provider.get_task(run_id, agent_id, 5))
    async with asyncio.timeout(5):
        while agent.datetime_last_checked_in == checked_in:
            await asyncio.sleep(0.01)
    assert agent.datetime_last_checked_in > checked_in

    task = await agents.task(agent_id=agent_id, command="echo", arguments={})
    message, payload = await waiting
    assert message["task_id"] == str(task.task_id)
    assert message["command"] == "echo"
    # Exact, and still an integer.
    assert message["data"] == {"large": LARGE_INTEGER}
    assert payload == TASK_PAYLOAD

    checked_in_before_submit = agent.datetime_last_checked_in
    chunks = [
        TASK_PAYLOAD[offset : offset + 64 * 1024]
        for offset in range(0, len(TASK_PAYLOAD), 64 * 1024)
    ]
    await provider.submit(
        run_id,
        agent_id,
        {
            "task_id": message["task_id"],
            "success": True,
            "message": "done",
            "data": {"large": LARGE_INTEGER},
        },
        *chunks,
        payload=pb2.AgentPayload(filename="out.txt", content_type="text/plain"),
    )
    assert agent.datetime_last_checked_in > checked_in_before_submit
    tasks_service = server_services.tasks
    async with asyncio.timeout(5):
        while task.state is not TaskState.SUCCEEDED:
            await asyncio.sleep(0.01)
            task = await tasks_service.get(task_id=task.task_id)
    page = await tasks_service.get_event_log_page(task_id=task.task_id)
    log = json.dumps(page.to_json())
    expected_digest = hashlib.sha256(TASK_PAYLOAD).hexdigest()
    for value in ("done", str(LARGE_INTEGER), expected_digest, "out.txt", "text/plain"):
        assert value in log


async def test_a_message_without_a_payload_has_none(provider, agents, run_id):
    agent_id = await provider.register_agent(run_id)
    await agents.task(agent_id=agent_id, command="ping", arguments={})

    message, payload = await provider.get_task(run_id, agent_id, 5)

    assert message["command"] == "ping"
    assert payload is None


@pytest.mark.parametrize(
    "message_json",
    [
        b"not json",
        b"\xff",
        b"{}",
        json.dumps({"agent_type": "unknown"}).encode(),
        json.dumps({"payload_id": UNKNOWN_ID}).encode(),
        json.dumps({"agent_type": AGENT_TYPE, "pid": "one"}).encode(),
    ],
)
async def test_a_registration_that_is_not_valid_is_refused(
    provider, agents, run_id, message_json
):
    await _assert_refused(
        provider.bridge.RegisterAgent(
            pb2.RegisterAgentRequest(run_id=run_id, message_json=message_json)
        ),
        grpc.StatusCode.INVALID_ARGUMENT,
    )
    assert agents.get_all() == []


async def test_task_output_that_is_not_valid_is_refused(
    provider, server_services, agents, run_id
):
    agent_id = await provider.register_agent(run_id)
    task = await agents.task(agent_id=agent_id, command="ping", arguments={})
    await provider.get_task(run_id, agent_id, 5)
    output = {"task_id": str(task.task_id), "success": True}

    invalid = grpc.StatusCode.INVALID_ARGUMENT
    not_found = grpc.StatusCode.NOT_FOUND
    submit = provider.submit
    await _assert_refused(submit(run_id, agent_id, {"success": True}), invalid)
    # Chunks of a payload that the header does not announce.
    await _assert_refused(submit(run_id, agent_id, output, b"a"), invalid)
    await _assert_refused(submit(run_id, UNKNOWN_ID, output), not_found)
    await _assert_refused(
        submit(
            run_id,
            agent_id,
            output,
            *[bytes(1024 * 1024)] * 3,
            payload=pb2.AgentPayload(),
        ),
        grpc.StatusCode.RESOURCE_EXHAUSTED,
    )
    task = await server_services.tasks.get(task_id=task.task_id)
    assert task.state is TaskState.RUNNING

    assert (await submit(run_id, agent_id, output)).delivered


# The agent is not told that its task ended, so a late result says nothing against it.
async def test_output_for_a_task_that_is_not_running_is_dropped_without_an_error(
    provider, server_services, agents, run_id
):
    agent_id = await provider.register_agent(run_id)
    task = await agents.task(agent_id=agent_id, command="ping", arguments={})
    await provider.get_task(run_id, agent_id, 5)
    await server_services.task_execution.cancel(task_id=task.task_id)

    for task_id in (str(task.task_id), UNKNOWN_ID):
        response = await provider.submit(
            run_id, agent_id, {"task_id": task_id, "success": True}
        )
        assert not response.delivered

    # The agent can still be tasked.
    await agents.task(agent_id=agent_id, command="ping", arguments={})
    message, _ = await provider.get_task(run_id, agent_id, 5)
    assert message["command"] == "ping"


async def test_a_call_about_what_does_not_exist_is_refused(provider, run_id):
    await _assert_refused(
        provider.get_task(run_id, UNKNOWN_ID), grpc.StatusCode.NOT_FOUND
    )
    await _assert_refused(
        provider.get_task(UNKNOWN_ID, UNKNOWN_ID), grpc.StatusCode.PERMISSION_DENIED
    )
    agent_id = await provider.register_agent(run_id)
    for timeout_seconds in (-1, float("nan")):
        await _assert_refused(
            provider.get_task(run_id, agent_id, timeout_seconds),
            grpc.StatusCode.INVALID_ARGUMENT,
        )


async def test_an_agent_belongs_to_the_listener_it_registered_with(
    provider, listeners, templates, run_id
):
    (template,) = templates.get_all()
    other = listeners.create(
        listener_template_id=template.listener_template_id,
        parameters={"domain": "example.org"},
    )
    other_run_id = await _start_run(listeners, other, provider)
    agent_id = await provider.register_agent(run_id)

    await _assert_refused(
        provider.get_task(other_run_id, agent_id), grpc.StatusCode.NOT_FOUND
    )


async def test_a_listener_that_ends_leaves_a_waiting_call_without_a_message(
    provider, listeners, listener, agents, run_id
):
    agent_id = await provider.register_agent(run_id)
    waiting = asyncio.create_task(provider.get_task(run_id, agent_id, 60))
    # Once the agent has checked in, the call is waiting.
    agent = agents.get(agent_id=agent_id)
    registered = agent.datetime_last_checked_in
    async with asyncio.timeout(5):
        while agent.datetime_last_checked_in == registered:
            await asyncio.sleep(0.01)

    await listeners.cancel(listener_id=listener.listener_id)
    async with asyncio.timeout(5):
        await _assert_refused(waiting, grpc.StatusCode.PERMISSION_DENIED)

    # So the task is still there for the next run.
    await agents.task(agent_id=agent_id, command="ping", arguments={})
    await provider.receive("cancel_listener")
    run_id = await _start_run(listeners, listener, provider)
    message, _ = await provider.get_task(run_id, agent_id, 5)
    assert message["command"] == "ping"


# ---- Disconnects ----


async def test_a_listener_and_its_agents_go_on_after_a_reconnect(
    provider, connect_provider, listeners, listener, templates, agents, run_id
):
    agent_id = await provider.register_agent(run_id)
    agent = agents.get(agent_id=agent_id)

    await provider.disconnect()
    await _wait_for_end(listener)
    assert listener.status.state is State.ERRORED
    assert "disconnected" in listener.status.error.message
    assert agent.status is AgentStatus.ORPHANED
    assert templates.get_all() == []
    with pytest.raises(ListenerStartError, match=LABEL):
        await _start(listeners, listener)
    ListenerModel(**listener.to_json())

    provider = await connect_provider()
    assert (await provider.register()).accepted
    new_run_id = await _start_run(listeners, listener, provider)
    assert await provider.get_task(new_run_id, agent_id) is None
    assert agent.connected_listener is listener
    assert agent.status is AgentStatus.ACTIVE
    await _assert_refused(
        provider.get_task(run_id, agent_id), grpc.StatusCode.PERMISSION_DENIED
    )


# Whether anything reads the status while the listener is stopped makes no difference.
@pytest.mark.parametrize("is_read_while_stopped", [True, False])
async def test_an_agent_is_inactive_after_a_restart_until_it_checks_in(
    provider, listeners, listener, agents, run_id, is_read_while_stopped
):
    agent_id = await provider.register_agent(run_id)
    agent = agents.get(agent_id=agent_id)
    assert agent.status is AgentStatus.ACTIVE

    await listeners.cancel(listener_id=listener.listener_id)
    await provider.receive("cancel_listener")
    if is_read_while_stopped:
        assert agent.status is AgentStatus.ORPHANED
    await _start_run(listeners, listener, provider)

    assert agent.status is AgentStatus.INACTIVE
    agents.check_in(agent_id=agent_id)
    assert agent.status is AgentStatus.ACTIVE


async def test_a_listener_can_be_updated_after_a_template_changes_options(
    provider, connect_provider, listeners, listener
):
    port = pb2.OptionSpec(
        name="port",
        required=True,
        single_value=pb2.SingleValueOption(
            constraints=pb2.PrimitiveConstraints(value_type=pb2.VALUE_TYPE_INTEGER)
        ),
    )
    await provider.disconnect()
    provider = await connect_provider()
    assert (await provider.register(options=[DOMAIN, port])).accepted

    # Starting adopts the new template before failing on the missing option.
    with pytest.raises(ListenerStartError, match="port"):
        await _start(listeners, listener)
    with pytest.raises(MissingRequiredListenerTemplateOptionError):
        listeners.update(
            listener_id=listener.listener_id,
            parameters={"domain": "new.example.com"},
        )

    # Supplying the added option succeeds and drops the removed option (`ttl`).
    updated = listeners.update(
        listener_id=listener.listener_id,
        parameters={"port": 443},
    )
    assert updated.parameters == {"domain": "example.com", "port": 443}

    starting = _start(listeners, listener)
    start = await provider.receive("start_listener")
    assert set(start.parameters) == {"domain", "port"}
    assert start.parameters["port"].primitive.integer_value == 443
    await provider.send(
        start_listener_ack=pb2.StartListenerAck(
            run_id=start.run_id, accepted=True, endpoint=ENDPOINT
        )
    )
    await starting


async def test_a_registration_denied_by_a_hook_fails_with_failed_precondition(
    provider, server_services, agents, run_id
):
    class _DenyRegistrationHook(BaseAgentHook):
        name = "grpc-deny"
        execution_triggers = {AgentLifecycleEvent.ON_REGISTERED}

        async def on_execute(self, event: AgentLifecycleEvent) -> None:
            raise SignalAgentRegistrationDeniedError(message="Denied by gate.")

    class _DeniedHandler(BaseAgentHandler):
        label = "tests.remote_listeners.denied_handler"
        name = "Denied Remote Handler"
        description = "Handler whose ON_REGISTERED hook denies registration."
        version = "0.1.0"
        compatible_framework_version = ">=0.1.0a1"
        authors = {"Test"}
        agent_type = "remote_denied_type"
        hooks = [_DenyRegistrationHook]

    handler = _DeniedHandler()
    await server_services.extensions.load(
        loaded=handler,
        kind=server_services.agent_handler_kind,
    )
    try:
        await _assert_refused(
            provider.register_agent(run_id, agent_type="remote_denied_type"),
            grpc.StatusCode.FAILED_PRECONDITION,
        )
        assert agents.get_all() == []
    finally:
        await server_services.extensions.unload(
            label=handler.label,
        )


# ---- Staging ----


async def test_consume_stage_streams_multi_chunk_file_and_records_metadata(
    provider, server_services, listener, run_id
):
    content = (b"consortium-remote-stage-bytes-" * 6000) + b"tail"
    assert len(content) > 128 * 1024
    asset = await server_services.assets.create_file(
        content=content,
        name="implant.bin",
    )
    stage = await server_services.staging.create(
        source_type=StageSourceType.ASSET,
        resource_id=asset.resource_id,
        key="remote/implant",
    )

    served_events = []

    async def _capture(event):
        served_events.append(event)

    server_services.events.register_handler(
        event_type=EventType.STAGE_SERVED,
        event_handler=_capture,
    )
    try:
        header, chunks = await provider.consume_stage(
            run_id=run_id,
            identifier="remote/implant",
            metadata={"remote_ip": "198.51.100.10"},
        )
    finally:
        server_services.events.deregister_handler(
            event_type=EventType.STAGE_SERVED,
            event_handler=_capture,
        )

    assert len(chunks) > 2
    assembled = b"".join(chunks)
    assert hashlib.sha256(assembled).digest() == hashlib.sha256(content).digest()
    assert header.stage_id == str(stage.stage_id)
    assert header.HasField("key")
    assert header.key == "remote/implant"
    assert header.size == len(content)
    assert header.filename == "implant.bin"
    assert header.content_type
    assert header.is_archive is False
    stage = await server_services.staging.get(stage_id=stage.stage_id)
    assert stage.download_count == 1
    assert len(served_events) == 1
    assert served_events[0].data["listener_id"] == str(listener.listener_id)
    assert served_events[0].data["metadata"] == {"remote_ip": "198.51.100.10"}


async def test_consume_stage_streams_directory_stage_as_zip_archive(
    provider, server_services, run_id
):
    zip_buf = io.BytesIO()
    with zipfile.ZipFile(zip_buf, mode="w") as archive:
        archive.writestr("loader.py", b"print('stage')\n")
        archive.writestr("lib/mod.txt", b"module-data")
    asset = await server_services.assets.create_directory(
        content=zip_buf.getvalue(),
        archive_file_format="zip",
        name="loader_dir",
    )
    stage = await server_services.staging.create(
        source_type=StageSourceType.ASSET,
        resource_id=asset.resource_id,
    )

    header, chunks = await provider.consume_stage(
        run_id=run_id,
        identifier=str(stage.stage_id),
    )
    assembled = b"".join(chunks)

    assert header.stage_id == str(stage.stage_id)
    assert not header.HasField("key")
    assert header.is_archive is True
    assert header.content_type == "application/zip"
    assert header.filename.endswith(".zip")
    assert header.size == len(assembled)
    with zipfile.ZipFile(io.BytesIO(assembled), mode="r") as archive:
        assert archive.read("loader.py") == b"print('stage')\n"
        assert archive.read("lib/mod.txt") == b"module-data"


async def test_consume_stage_streams_empty_file_as_header_only(
    provider, server_services, run_id
):
    asset = await server_services.assets.create_file(
        content=b"",
        name="empty.bin",
    )
    stage = await server_services.staging.create(
        source_type=StageSourceType.ASSET,
        resource_id=asset.resource_id,
        key="empty",
    )

    header, chunks = await provider.consume_stage(run_id=run_id, identifier=stage.key)

    assert header.stage_id == str(stage.stage_id)
    assert header.size == 0
    assert chunks == []


async def test_consume_stage_rejects_unknown_or_stopped_run_with_permission_denied(
    provider, server_services, listeners, listener, run_id
):
    asset = await server_services.assets.create_file(
        content=b"payload",
        name="small.bin",
    )
    stage = await server_services.staging.create(
        source_type=StageSourceType.ASSET,
        resource_id=asset.resource_id,
        key="run-check",
    )

    await _assert_refused(
        provider.consume_stage(UNKNOWN_ID, stage.key),
        grpc.StatusCode.PERMISSION_DENIED,
    )

    await listeners.cancel(listener_id=listener.listener_id)
    await provider.receive("cancel_listener")
    await _assert_refused(
        provider.consume_stage(run_id, stage.key),
        grpc.StatusCode.PERMISSION_DENIED,
    )
    stage = await server_services.staging.get(stage_id=stage.stage_id)
    assert stage.download_count == 0


async def test_consume_stage_rejects_unknown_stage_with_not_found(provider, run_id):
    await _assert_refused(
        provider.consume_stage(run_id, "does-not-exist"),
        grpc.StatusCode.NOT_FOUND,
    )
    # Very long identifiers must still return NOT_FOUND without exceeding gRPC
    # trailer limits.
    await _assert_refused(
        provider.consume_stage(run_id, "x" * 16_384),
        grpc.StatusCode.NOT_FOUND,
    )


@pytest.mark.parametrize(
    "bad_metadata",
    [
        pytest.param(b"{", id="malformed-json"),
        pytest.param(b"\xff", id="invalid-utf8"),
        pytest.param(b"[]", id="not-an-object"),
        pytest.param(b'{"a": NaN}', id="nan-constant"),
        pytest.param(b'{"a": 1e999}', id="overflow-infinity"),
        pytest.param(b'{"a":' * 2000 + b"1" + b"}" * 2000, id="too-deep"),
        pytest.param(b'{"x": "\\ud800"}', id="lone-surrogate"),
        pytest.param(b'{"x": "' + b"a" * (64 * 1024) + b'"}', id="over-64kib"),
    ],
)
async def test_consume_stage_rejects_invalid_metadata_with_invalid_argument(
    provider, server_services, run_id, bad_metadata
):
    asset = await server_services.assets.create_file(
        content=b"payload",
        name="small.bin",
    )
    stage = await server_services.staging.create(
        source_type=StageSourceType.ASSET,
        resource_id=asset.resource_id,
        key="meta-check",
        max_downloads=1,
    )

    await _assert_refused(
        provider.consume_stage(run_id, stage.key, metadata=bad_metadata),
        grpc.StatusCode.INVALID_ARGUMENT,
    )
    stage = await server_services.staging.get(stage_id=stage.stage_id)
    assert stage.download_count == 0


async def test_consume_stage_enforces_status_scoping_exhaustion_and_missing_resource(
    provider, server_services, listeners, templates, run_id
):
    asset = await server_services.assets.create_file(
        content=b"payload",
        name="small.bin",
    )
    (template,) = templates.get_all()
    other_listener = listeners.create(
        listener_template_id=template.listener_template_id,
        parameters={"domain": "other.example.org"},
    )
    other_run_id = await _start_run(listeners, other_listener, provider)

    disabled_stage = await server_services.staging.create(
        source_type=StageSourceType.ASSET,
        resource_id=asset.resource_id,
        key="disabled",
        enabled=False,
    )
    burn_stage = await server_services.staging.create(
        source_type=StageSourceType.ASSET,
        resource_id=asset.resource_id,
        key="burn",
        max_downloads=1,
    )
    scoped_stage = await server_services.staging.create(
        source_type=StageSourceType.ASSET,
        resource_id=asset.resource_id,
        key="scoped",
        allowed_listener_ids={other_listener.listener_id},
    )
    missing_asset = await server_services.assets.create_file(
        content=b"ephemeral",
        name="ephemeral.bin",
    )
    missing_stage = await server_services.staging.create(
        source_type=StageSourceType.ASSET,
        resource_id=missing_asset.resource_id,
        key="missing",
    )
    await server_services.assets.delete(
        resource_id=missing_asset.resource_id,
    )

    await _assert_refused(
        provider.consume_stage(run_id, disabled_stage.key),
        grpc.StatusCode.FAILED_PRECONDITION,
    )
    await _assert_refused(
        provider.consume_stage(run_id, scoped_stage.key),
        grpc.StatusCode.FAILED_PRECONDITION,
    )
    _, scoped_chunks = await provider.consume_stage(other_run_id, scoped_stage.key)
    assert b"".join(scoped_chunks) == b"payload"

    _, burn_chunks = await provider.consume_stage(run_id, burn_stage.key)
    assert b"".join(burn_chunks) == b"payload"
    await _assert_refused(
        provider.consume_stage(run_id, burn_stage.key),
        grpc.StatusCode.FAILED_PRECONDITION,
    )

    await _assert_refused(
        provider.consume_stage(run_id, missing_stage.key),
        grpc.StatusCode.FAILED_PRECONDITION,
    )


async def test_consume_stage_returns_internal_without_database_detail(
    provider, server_services, run_id, monkeypatch
):
    asset = await server_services.assets.create_file(
        content=b"payload",
        name="small.bin",
    )
    await server_services.staging.create(
        source_type=StageSourceType.ASSET,
        resource_id=asset.resource_id,
        key="database-error",
    )

    async def _fail(*args, **kwargs):
        raise StagingDatabaseError(
            operation="reserve a stage download",
            underlying_error="injected database detail",
        )

    monkeypatch.setattr(server_services.staging, "consume", _fail)

    with pytest.raises(grpc.aio.AioRpcError) as exc_info:
        await provider.consume_stage(run_id, "database-error")

    assert exc_info.value.code() == grpc.StatusCode.INTERNAL
    assert "injected" not in exc_info.value.details()


async def test_consume_stage_returns_internal_on_pre_header_and_mid_stream_fs_errors(
    provider, server_services, run_id, monkeypatch
):
    content = b"chunk-data-" * 12_000
    asset = await server_services.assets.create_file(
        content=content,
        name="failing.bin",
    )
    stage = await server_services.staging.create(
        source_type=StageSourceType.ASSET,
        resource_id=asset.resource_id,
        key="fs-error",
    )

    # Pre-header filesystem error during consume rolls back the download count.
    async def _fail_build_delivery(record, resource):
        raise RepositoryResourceFileSystemError(
            operation="read stage",
            path=str(resource.path),
            underlying_error="Simulated pre-header read failure.",
        )

    monkeypatch.setattr(
        server_services.staging, "_build_delivery", _fail_build_delivery
    )
    await _assert_refused(
        provider.consume_stage(run_id, stage.key),
        grpc.StatusCode.INTERNAL,
    )
    stage = await server_services.staging.get(stage_id=stage.stage_id)
    assert stage.download_count == 0
    monkeypatch.undo()

    # Mid-stream filesystem error after StageHeader returns INTERNAL and closes delivery.
    real_consume = server_services.staging.consume
    closed = asyncio.Event()

    class _MidStreamFailingDelivery:
        def __init__(self, inner):
            self._inner = inner
            self.stage_id = inner.stage_id
            self.key = inner.key
            self.size = inner.size
            self.filename = inner.filename
            self.content_type = inner.content_type
            self.is_archive = inner.is_archive

        async def __aenter__(self):
            await self._inner.__aenter__()
            return self

        async def __aexit__(self, exc_type, exc, tb):
            await self._inner.__aexit__(exc_type, exc, tb)
            closed.set()

        def close(self):
            self._inner.close()
            closed.set()

        async def __aiter__(self):
            yield b"first-chunk"
            raise RepositoryResourceFileSystemError(
                operation="stream stage",
                path="failing.bin",
                underlying_error="Simulated mid-stream read failure.",
            )

    async def _wrap_consume(*args, **kwargs):
        return _MidStreamFailingDelivery(await real_consume(*args, **kwargs))

    monkeypatch.setattr(server_services.staging, "consume", _wrap_consume)

    received_parts = []
    with pytest.raises(grpc.aio.AioRpcError) as exc_info:
        async for part in provider.bridge.ConsumeStage(
            pb2.ConsumeStageRequest(run_id=run_id, identifier=stage.key)
        ):
            received_parts.append(part)
    assert exc_info.value.code() == grpc.StatusCode.INTERNAL
    assert received_parts[0].WhichOneof("part") == "header"
    assert any(p.WhichOneof("part") == "chunk" for p in received_parts[1:])
    async with asyncio.timeout(5):
        await closed.wait()


async def test_consume_stage_cancels_and_refunds_when_listener_run_ends_during_prep(
    provider, server_services, listeners, listener, run_id, monkeypatch
):
    zip_buf = io.BytesIO()
    with zipfile.ZipFile(zip_buf, mode="w") as archive:
        archive.writestr("a.txt", b"data")
    asset = await server_services.assets.create_directory(
        content=zip_buf.getvalue(),
        archive_file_format="zip",
        name="slow_dir",
    )
    stage = await server_services.staging.create(
        source_type=StageSourceType.ASSET,
        resource_id=asset.resource_id,
        key="slow-pack",
        max_downloads=1,
    )

    real_pack = staging_module.pack_directory_to_spool
    started = threading.Event()
    release = threading.Event()

    def _blocking_pack(directory_path):
        started.set()
        release.wait(timeout=10)
        return real_pack(directory_path=directory_path)

    monkeypatch.setattr(staging_module, "pack_directory_to_spool", _blocking_pack)
    try:
        fetching = asyncio.create_task(provider.consume_stage(run_id, stage.key))
        assert await asyncio.to_thread(started.wait, 5)

        await listeners.cancel(listener_id=listener.listener_id)
        await provider.receive("cancel_listener")
        await _assert_refused(fetching, grpc.StatusCode.PERMISSION_DENIED)
        stage = await server_services.staging.get(stage_id=stage.stage_id)
        assert stage.download_count == 0
    finally:
        release.set()


async def test_consume_stage_client_cancel_refunds_prep_and_closes_mid_stream(
    provider, server_services, run_id, monkeypatch
):
    # Client cancellation during directory packing refunds the reserved download.
    zip_buf = io.BytesIO()
    with zipfile.ZipFile(zip_buf, mode="w") as archive:
        archive.writestr("a.txt", b"data")
    dir_asset = await server_services.assets.create_directory(
        content=zip_buf.getvalue(),
        archive_file_format="zip",
        name="cancel_dir",
    )
    dir_stage = await server_services.staging.create(
        source_type=StageSourceType.ASSET,
        resource_id=dir_asset.resource_id,
        key="cancel-prep",
        max_downloads=1,
    )

    real_pack = staging_module.pack_directory_to_spool
    started = threading.Event()
    release = threading.Event()

    def _blocking_pack(directory_path):
        started.set()
        release.wait(timeout=10)
        return real_pack(directory_path=directory_path)

    monkeypatch.setattr(staging_module, "pack_directory_to_spool", _blocking_pack)
    try:
        call = provider.bridge.ConsumeStage(
            pb2.ConsumeStageRequest(run_id=run_id, identifier=dir_stage.key)
        )
        reading = asyncio.create_task(call.read())
        assert await asyncio.to_thread(started.wait, 5)
        call.cancel()
        with pytest.raises((asyncio.CancelledError, grpc.aio.AioRpcError)):
            await reading
        async with asyncio.timeout(5):
            while (
                await server_services.staging.get(stage_id=dir_stage.stage_id)
            ).download_count != 0:
                await asyncio.sleep(0.01)
    finally:
        release.set()
    monkeypatch.undo()

    # Client cancellation mid-stream closes the underlying StageDelivery.
    file_asset = await server_services.assets.create_file(
        content=b"streaming-bytes-" * 16_000,
        name="stream.bin",
    )
    file_stage = await server_services.staging.create(
        source_type=StageSourceType.ASSET,
        resource_id=file_asset.resource_id,
        key="cancel-stream",
    )

    real_consume = server_services.staging.consume
    closed = asyncio.Event()
    pause_stream = asyncio.Event()

    class _PausingDelivery:
        def __init__(self, inner):
            self._inner = inner
            self.stage_id = inner.stage_id
            self.key = inner.key
            self.size = inner.size
            self.filename = inner.filename
            self.content_type = inner.content_type
            self.is_archive = inner.is_archive

        async def __aenter__(self):
            await self._inner.__aenter__()
            return self

        async def __aexit__(self, exc_type, exc, tb):
            await self._inner.__aexit__(exc_type, exc, tb)
            closed.set()

        def close(self):
            self._inner.close()
            closed.set()

        async def __aiter__(self):
            yield b"first-part"
            await pause_stream.wait()

    async def _wrap_consume(*args, **kwargs):
        return _PausingDelivery(await real_consume(*args, **kwargs))

    monkeypatch.setattr(server_services.staging, "consume", _wrap_consume)
    try:
        call = provider.bridge.ConsumeStage(
            pb2.ConsumeStageRequest(run_id=run_id, identifier=file_stage.key)
        )
        first = await call.read()
        assert first.WhichOneof("part") == "header"
        second = await call.read()
        assert second.WhichOneof("part") == "chunk"
        call.cancel()
        async with asyncio.timeout(5):
            await closed.wait()
    finally:
        pause_stream.set()


async def test_register_agent_returns_permission_denied_when_run_ends_during_hook(
    provider, server_services, listeners, listener, agents, run_id
):
    hook_started = asyncio.Event()
    hook_release = asyncio.Event()

    class _SlowRegistrationHook(BaseAgentHook):
        name = "grpc-slow-hook"
        execution_triggers = {AgentLifecycleEvent.ON_REGISTERED}

        async def on_execute(self, event: AgentLifecycleEvent) -> None:
            hook_started.set()
            await hook_release.wait()

    class _SlowHandler(BaseAgentHandler):
        label = "tests.remote_listeners.slow_handler"
        name = "Slow Remote Handler"
        description = "Handler whose ON_REGISTERED hook waits while listener stops."
        version = "0.1.0"
        compatible_framework_version = ">=0.1.0a1"
        authors = {"Test"}
        agent_type = "remote_slow_type"
        hooks = [_SlowRegistrationHook]

    handler = _SlowHandler()
    await server_services.extensions.load(
        loaded=handler,
        kind=server_services.agent_handler_kind,
    )
    try:
        registering = asyncio.create_task(
            provider.register_agent(run_id, agent_type="remote_slow_type")
        )
        async with asyncio.timeout(5):
            await hook_started.wait()

        await listeners.cancel(listener_id=listener.listener_id)
        await provider.receive("cancel_listener")
        await _assert_refused(registering, grpc.StatusCode.PERMISSION_DENIED)
        assert agents.get_all() == []
    finally:
        hook_release.set()
        await server_services.extensions.unload(
            label=handler.label,
        )
