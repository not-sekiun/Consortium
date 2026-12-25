import asyncio
import hashlib
import io
import pathlib
import zipfile

import grpc
import pytest

from consortium.api.models.agent_generator_models import AgentGeneratorModel
from consortium.api.models.agent_template_models import AgentTemplateModel
from consortium.api.models.enums import EventType, State
from consortium.framework.framework_exceptions.agent_generators_framework_exceptions import (
    AgentGeneratorNotRunningError,
    AgentGeneratorStartError,
    AgentGeneratorStopError,
)
from consortium.framework.framework_exceptions.agent_templates_framework_exceptions import (
    MissingRequiredAgentTemplateOptionError,
)
from consortium.server.grpc.generated import (
    generator_provider_pb2 as pb2,
    generator_provider_pb2_grpc as pb2_grpc,
)
from consortium.server.models.logging_models import LoggingConfigModel
from consortium.server.models.server_models import GrpcConfigModel, ServerConfigModel
from consortium.server.remote import remote_agent_generator
from consortium.server.server import Server
from consortium.server.server_services import build_server_services
from consortium.server.services.agent_generators_service import AgentGeneratorsService
from tests.server_helpers import run_server
from tests.server_tests.conftest import AGENT_TYPE, HANDLER_LABEL, unused_port
from tests.services_tests.conftest import (
    RecordingEventsService,
    flush_background_tasks,
)

pytestmark = pytest.mark.anyio

LABEL = "tests.agents.remote"
MAX_PAYLOAD_BYTES = 2 * 1024 * 1024


@pytest.fixture(scope="module")
def anyio_backend():
    return "asyncio"


# See test_grpc_server.py.
@pytest.fixture(scope="module", autouse=True)
async def event_loop_of_module(anyio_backend):
    yield


def _option(name: str, required: bool, value_type: int, **default) -> pb2.OptionSpec:
    return pb2.OptionSpec(
        name=name,
        required=required,
        single_value=pb2.SingleValueOption(
            constraints=pb2.PrimitiveConstraints(value_type=value_type), **default
        ),
    )


HOST = _option("host", True, pb2.VALUE_TYPE_STRING)
JITTER = _option(
    "jitter",
    False,
    pb2.VALUE_TYPE_FLOAT,
    default_value=pb2.Primitive(float_value=0.5),
)
NOTE = _option("note", False, pb2.VALUE_TYPE_STRING)


def _registration(**fields) -> pb2.RegisterTemplate:
    return pb2.RegisterTemplate(
        **{
            "request_id": "1",
            "label": LABEL,
            "name": "Remote",
            "version": "1.2.0",
            "compatible_framework_version": ">=0.1.0a1",
            "authors": ["someone"],
            "agent_type": AGENT_TYPE,
            "compatible_listener_types": ["http"],
            "options": [HOST, JITTER, NOTE],
            "build_steps": [
                pb2.BuildStepSpec(name="compile", description="Compiles it."),
                pb2.BuildStepSpec(name="sign"),
            ],
            **fields,
        }
    )


# A provider at the other end of a real connection.
class _Provider:
    def __init__(self, channel: grpc.aio.Channel):
        self.stream = pb2_grpc.ProviderControlStub(channel).Connect()
        self.bridge = pb2_grpc.GeneratorBridgeStub(channel)
        self.session_id = ""

    async def send(self, **event) -> None:
        await self.stream.write(pb2.ProviderEvent(**event))

    async def receive(self, kind: str):
        async with asyncio.timeout(5):
            command = await self.stream.read()
        assert command is not grpc.aio.EOF
        assert command.WhichOneof("payload") == kind
        return getattr(command, kind)

    async def register(self, **fields) -> pb2.RegistrationResult:
        await self.send(register_template=_registration(**fields))
        return await self.receive("registration_result")

    # Uploads the payload of the build that was started last.
    def upload(self, start: pb2.StartBuild, *chunks: bytes, **header):
        header = {
            "session_id": self.session_id,
            "build_id": start.build_id,
            "payload_id": start.payload_id,
            **header,
        }
        return self.bridge.UploadPayload(
            iter(
                [
                    pb2.UploadPayloadRequest(header=pb2.UploadPayloadHeader(**header)),
                    *(pb2.UploadPayloadRequest(chunk=chunk) for chunk in chunks),
                ]
            )
        )

    async def disconnect(self) -> None:
        await self.stream.done_writing()
        assert await self.stream.code() == grpc.StatusCode.OK


@pytest.fixture
async def connect_provider(start_server, open_channel):
    _, port = await start_server(max_payload_bytes=MAX_PAYLOAD_BYTES)

    async def connect_one() -> _Provider:
        provider = _Provider(channel=await open_channel(port))
        await provider.send(
            hello=pb2.ProviderHello(provider_name="build-box", protocol_version="1.0")
        )
        provider.session_id = (await provider.receive("welcome")).session_id
        return provider

    return connect_one


@pytest.fixture
async def provider(connect_provider):
    provider = await connect_provider()
    assert (await provider.register()).accepted
    return provider


@pytest.fixture
def events():
    return RecordingEventsService()


@pytest.fixture
def generators(remote_provider_services, events):
    return AgentGeneratorsService(
        agent_templates_service=remote_provider_services.templates,
        events_service=events,
    )


@pytest.fixture
def templates(remote_provider_services):
    return remote_provider_services.templates


def _create(generators, templates, **parameters):
    return generators.create_agent_generator_from_agent_template_by_agent_template_id(
        agent_template_id=templates.get_agent_template_by_label(
            label=LABEL
        ).agent_template_id,
        parameters=parameters or {"host": "10.0.0.1"},
    )


@pytest.fixture
async def generator(anyio_backend, generators, templates, provider):
    return _create(generators, templates)


def _start(generators, generator) -> asyncio.Task:
    return asyncio.create_task(
        generators.start_agent_generator_by_agent_generator_id(
            agent_generator_id=generator.agent_generator_id, blocking=True
        )
    )


async def _start_build(generators, generator, provider) -> str:
    return (await _start_build_with_payload(generators, generator, provider)).build_id


async def _start_build_with_payload(generators, generator, provider) -> pb2.StartBuild:
    starting = _start(generators, generator)
    start = await provider.receive("start_build")
    await provider.send(
        start_build_ack=pb2.StartBuildAck(build_id=start.build_id, accepted=True)
    )
    await starting
    return start


async def _wait_for(condition) -> None:
    async with asyncio.timeout(5):
        while not condition():
            await asyncio.sleep(0.01)


async def _wait_for_end(generator) -> None:
    async with asyncio.timeout(5):
        await generator.wait_until_stopped()


async def _finish(provider, build_id: str, **result) -> None:
    await provider.send(build_finished=pb2.BuildFinished(build_id=build_id, **result))


def _step_states(generator) -> list[State]:
    return [step.status.state for step in generator.agent_generator_build_steps]


# ---- Templates ----


async def test_a_registered_template_is_like_a_local_one(provider, templates):
    template = templates.get_agent_template_by_label(label=LABEL)
    model = AgentTemplateModel(**template.to_json())

    assert model.name == "Remote"
    assert model.version == "1.2.0"
    assert model.agent_type == AGENT_TYPE
    assert set(model.options) == {"host", "jitter", "note"}
    assert templates.get_all_agent_templates() == [template]
    assert templates.get_agent_templates_by_compatible_listener_type(
        listener_type="http"
    ) == [template]
    assert (
        templates.get_agent_template_by_agent_template_id(
            agent_template_id=template.agent_template_id
        )
        is template
    )


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({"label": "not a label"}, "label"),
        ({"label": HANDLER_LABEL}, "in use"),
        ({"version": "one"}, "version"),
        ({"compatible_framework_version": "one"}, "specifier"),
        ({"compatible_framework_version": ">=999"}, "999"),
        ({"agent_type": "unknown"}, "unknown"),
        ({"options": [HOST, HOST]}, "option"),
        ({"options": [pb2.OptionSpec(name="typeless")]}, "typeless"),
        ({"build_steps": [pb2.BuildStepSpec(name="a")] * 2}, "build step"),
        ({"build_steps": [pb2.BuildStepSpec()]}, "build step"),
    ],
)
async def test_a_bad_template_is_refused(connect_provider, templates, fields, message):
    provider = await connect_provider()

    result = await provider.register(request_id="7", **fields)

    assert not result.accepted
    assert result.request_id == "7"
    assert message in result.error_message
    assert templates.get_all_agent_templates() == []
    # The connection is still good.
    assert (await provider.register()).accepted


async def test_a_label_can_be_registered_again_once_it_is_free(
    provider, connect_provider, templates
):
    other = await connect_provider()
    assert not (await other.register()).accepted

    await provider.send(unregister_template=pb2.UnregisterTemplate(label=LABEL))
    await _wait_for(lambda: templates.get_all_agent_templates() == [])
    assert (await other.register()).accepted

    await other.disconnect()
    await _wait_for(lambda: templates.get_all_agent_templates() == [])
    assert (await provider.register()).accepted


async def test_unregistering_a_template_of_another_provider_does_nothing(
    provider, connect_provider, templates
):
    other = await connect_provider()
    await other.send(unregister_template=pb2.UnregisterTemplate(label=LABEL))
    # Still connected: it is answered.
    assert not (await other.register()).accepted
    assert len(templates.get_all_agent_templates()) == 1


async def test_options_are_checked_when_a_generator_is_created(
    provider, generators, templates
):
    with pytest.raises(MissingRequiredAgentTemplateOptionError):
        _create(generators, templates, jitter=0.1)


# ---- Builds ----


async def test_a_build_runs_and_completes(provider, generators, generator, events):
    starting = _start(generators, generator)
    start = await provider.receive("start_build")
    assert start.template_label == LABEL
    assert start.payload_id
    assert dict(start.parameters) == {
        "host": pb2.OptionValue(primitive=pb2.Primitive(string_value="10.0.0.1")),
        "jitter": pb2.OptionValue(primitive=pb2.Primitive(float_value=0.5)),
    }
    build_id = start.build_id

    # All at once, as from a build that is quicker than the operator's request.
    await provider.send(
        start_build_ack=pb2.StartBuildAck(build_id=build_id, accepted=True)
    )
    await provider.send(
        build_step_update=pb2.BuildStepUpdate(
            build_id=build_id, step_name="compile", state=pb2.BUILD_STEP_STATE_RUNNING
        )
    )
    await provider.send(
        build_log_entry=pb2.BuildLogEntry(
            build_id=build_id, type=pb2.LOG_ENTRY_TYPE_WARNING, message="Slow {disk}"
        )
    )
    await provider.send(
        build_step_update=pb2.BuildStepUpdate(
            build_id=build_id, step_name="compile", state=pb2.BUILD_STEP_STATE_COMPLETED
        )
    )
    await _finish(provider, build_id, success=True)
    await starting
    await _wait_for_end(generator)

    model = AgentGeneratorModel(**generator.to_json())
    assert model.status.state is State.COMPLETED
    assert model.event_log.current_progress.percent_complete == 100
    assert "Slow {disk}" in [entry.message for entry in model.event_log.entries]
    compile_step, sign_step = model.agent_generator_build_steps
    assert compile_step.status.state is State.COMPLETED
    assert compile_step.time_elapsed_in_seconds >= 0
    assert sign_step.status.state is State.INITIALIZED
    await flush_background_tasks()
    assert len(events.events_of_type(EventType.AGENT_GENERATOR_COMPLETED)) == 1


async def test_progress_is_shown_while_a_build_runs(provider, generators, generator):
    build_id = await _start_build(generators, generator, provider)

    await provider.send(
        build_progress=pb2.BuildProgress(
            build_id=build_id, percent_complete=40, message="Linking"
        )
    )
    await _wait_for(lambda: generator.event_logger.current_progress is not None)
    progress = generator.event_logger.current_progress
    assert (progress.percent_complete, progress.message) == (40, "Linking")

    # Reports that make no sense are shown to the operator and do not end the build.
    await provider.send(
        build_progress=pb2.BuildProgress(
            build_id=build_id, percent_complete=float("nan")
        )
    )
    await provider.send(
        build_step_update=pb2.BuildStepUpdate(
            build_id=build_id, step_name="other", state=pb2.BUILD_STEP_STATE_RUNNING
        )
    )
    await _wait_for(lambda: generator.event_logger.total_count == 2)
    assert generator.event_logger.current_progress == progress
    assert generator.status.state is State.RUNNING


async def test_a_failed_build_shows_the_message_of_the_provider(
    provider, generators, generator, events
):
    build_id = await _start_build(generators, generator, provider)
    await provider.send(
        build_step_update=pb2.BuildStepUpdate(
            build_id=build_id, step_name="compile", state=pb2.BUILD_STEP_STATE_RUNNING
        )
    )
    await _finish(provider, build_id, error_message="No compiler.")
    await _wait_for_end(generator)

    assert generator.status.state is State.ERRORED
    assert "No compiler." in generator.status.error.message
    # The provider never said how the step ended.
    assert _step_states(generator) == [State.ERRORED, State.INITIALIZED]
    await flush_background_tasks()
    assert len(events.events_of_type(EventType.AGENT_GENERATOR_RUNTIME_ERRORED)) == 1

    # It starts again from nothing.
    build_id = await _start_build(generators, generator, provider)
    assert _step_states(generator) == [State.INITIALIZED, State.INITIALIZED]
    await _finish(provider, build_id, success=True)
    await _wait_for_end(generator)
    assert generator.status.state is State.COMPLETED


async def test_a_provider_can_refuse_a_build(provider, generators, generator):
    starting = _start(generators, generator)
    build_id = (await provider.receive("start_build")).build_id
    await provider.send(
        start_build_ack=pb2.StartBuildAck(build_id=build_id, error_message="Busy.")
    )
    with pytest.raises(AgentGeneratorStartError, match="Busy."):
        await starting
    assert generator.status.state is State.INITIALIZED

    # Nothing is left of it: the next command is the next build, not a CancelBuild.
    await _start_build(generators, generator, provider)


async def test_a_build_that_is_not_answered_is_cancelled(
    provider, generators, generator, monkeypatch
):
    monkeypatch.setattr(remote_agent_generator, "_START_ANSWER_TIMEOUT_SECONDS", 0.2)
    starting = _start(generators, generator)
    build_id = (await provider.receive("start_build")).build_id
    with pytest.raises(AgentGeneratorStartError, match="0.2 seconds"):
        await starting
    assert (await provider.receive("cancel_build")).build_id == build_id

    # An answer that comes too late changes nothing.
    await provider.send(
        start_build_ack=pb2.StartBuildAck(build_id=build_id, accepted=True)
    )
    monkeypatch.undo()
    await _start_build(generators, generator, provider)


async def test_a_start_that_is_cancelled_cancels_the_build(
    provider, generators, generator
):
    starting = _start(generators, generator)
    build_id = (await provider.receive("start_build")).build_id
    starting.cancel()
    assert (await provider.receive("cancel_build")).build_id == build_id
    await asyncio.wait([starting])
    assert generator.status.state is State.INITIALIZED


@pytest.mark.parametrize(
    ("value_type", "value"),
    [(pb2.VALUE_TYPE_INTEGER, 2**63), (pb2.VALUE_TYPE_FLOAT, 10**400)],
)
async def test_a_number_too_large_to_send_fails_the_start(
    connect_provider, generators, templates, value_type, value
):
    provider = await connect_provider()
    number = _option("number", True, value_type)
    assert (await provider.register(options=[number])).accepted
    generator = _create(generators, templates, number=value)
    with pytest.raises(AgentGeneratorStartError, match="cannot be sent"):
        await _start(generators, generator)


async def test_a_build_can_be_stopped(provider, generators, generator):
    build_id = await _start_build(generators, generator, provider)

    def stop() -> asyncio.Task:
        return asyncio.create_task(
            generators.stop_agent_generator_by_agent_generator_id(
                agent_generator_id=generator.agent_generator_id, blocking=True
            )
        )

    stopping = stop()
    assert (await provider.receive("stop_build")).build_id == build_id
    await provider.send(
        stop_build_ack=pb2.StopBuildAck(build_id=build_id, error_message="Signing.")
    )
    with pytest.raises(AgentGeneratorStopError, match="Signing."):
        await stopping
    assert generator.status.state is State.RUNNING

    # Its stop is given up, and the provider ends the build after all.
    stopping = stop()
    await provider.receive("stop_build")
    stopping.cancel()
    await asyncio.wait([stopping])
    assert generator.status.state is State.RUNNING
    await provider.send(
        stop_build_ack=pb2.StopBuildAck(build_id=build_id, accepted=True)
    )
    await _wait_for_end(generator)
    assert generator.status.state is State.ERRORED

    build_id = await _start_build(generators, generator, provider)
    await provider.send(
        build_step_update=pb2.BuildStepUpdate(
            build_id=build_id, step_name="compile", state=pb2.BUILD_STEP_STATE_RUNNING
        )
    )
    await _wait_for(lambda: _step_states(generator)[0] is State.RUNNING)
    stopping = stop()
    await provider.receive("stop_build")
    await provider.send(
        stop_build_ack=pb2.StopBuildAck(build_id=build_id, accepted=True)
    )
    await stopping
    assert generator.status.state is State.STOPPED
    assert _step_states(generator)[0] is State.STOPPED


async def test_a_build_that_finishes_while_it_is_stopped_is_stopped(
    provider, generators, generator
):
    build_id = await _start_build(generators, generator, provider)
    stopping = asyncio.create_task(
        generators.stop_agent_generator_by_agent_generator_id(
            agent_generator_id=generator.agent_generator_id, blocking=True
        )
    )
    await provider.receive("stop_build")
    await _finish(provider, build_id, success=True)
    await stopping
    assert generator.status.state is State.STOPPED


@pytest.mark.parametrize("is_cancel_cancelled", [False, True])
async def test_a_cancelled_build_is_cancelled_at_the_provider(
    provider, generators, generator, is_cancel_cancelled
):
    build_id = await _start_build(generators, generator, provider)
    cancelling = asyncio.create_task(
        generators.cancel_agent_generator_by_agent_generator_id(
            agent_generator_id=generator.agent_generator_id
        )
    )
    if is_cancel_cancelled:
        # Lets it begin, but not finish.
        await asyncio.sleep(0)
        cancelling.cancel()
    await asyncio.wait([cancelling])
    assert cancelling.cancelled() is is_cancel_cancelled

    assert (await provider.receive("cancel_build")).build_id == build_id
    assert generator.status.state is State.CANCELLED

    # What the provider still had to say about it.
    await _finish(provider, build_id, success=True)
    await _start_build(generators, generator, provider)


# ---- Payloads ----


@pytest.fixture
def payloads(remote_provider_services):
    return remote_provider_services.payloads


async def _assert_refused(upload, code: grpc.StatusCode) -> None:
    with pytest.raises(grpc.aio.AioRpcError) as error:
        await upload
    assert error.value.code() == code


async def test_a_build_uploads_its_payload(
    provider, generators, generator, payloads, templates
):
    start = await _start_build_with_payload(generators, generator, provider)
    # More than is kept in memory.
    chunks = [b"\r\n\x00a" * 100_000, b"b" * 400_000]
    content = b"".join(chunks)

    header = pb2.UploadPayloadHeader()
    header.payload_data.update({"entry_point": "main"})

    response = await provider.upload(
        start,
        *chunks,
        name="agent.exe",
        description="For the lab.",
        sha256_hex=hashlib.sha256(content).hexdigest().upper(),
        payload_data=header.payload_data,
    )

    assert response.bytes_received == len(content)
    payload = payloads.get_payload_by_resource_id(resource_id=start.payload_id)
    assert payload.path.read_bytes() == content
    assert (payload.name, payload.description) == ("agent.exe", "For the lab.")
    data = payload.data
    assert data["agent_type"] == AGENT_TYPE
    assert data["agent_template"]["label"] == LABEL
    assert data["build_parameters"] == generator.parameters
    assert data["payload_data"] == {"entry_point": "main"}
    assert payload.resolved_agent_template is templates.get_agent_template_by_label(
        label=LABEL
    )
    entries = generator.to_json()["event_log"]["entries"]
    assert "agent.exe" in entries[-1]["message"]

    await _assert_refused(
        provider.upload(start, b"again"), grpc.StatusCode.ALREADY_EXISTS
    )


async def test_an_archive_becomes_a_directory(
    provider, generators, generator, payloads
):
    start = await _start_build_with_payload(generators, generator, provider)
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as file:
        file.writestr("bin/agent", b"content")

    # One that is not valid can be uploaded again.
    for bad in ({"archive_format": "zip"}, {"archive_format": "rar"}):
        await _assert_refused(
            provider.upload(start, b"not an archive", **bad),
            grpc.StatusCode.INVALID_ARGUMENT,
        )
    await provider.upload(start, archive.getvalue(), archive_format="zip")

    payload = payloads.get_payload_by_resource_id(resource_id=start.payload_id)
    assert (payload.path / "bin" / "agent").read_bytes() == b"content"


async def test_content_that_is_not_right_is_refused(
    provider, generators, generator, payloads
):
    start = await _start_build_with_payload(generators, generator, provider)

    await _assert_refused(
        provider.upload(start, b"content", sha256_hex="0" * 64),
        grpc.StatusCode.DATA_LOSS,
    )
    await _assert_refused(
        provider.upload(start, b"content", payload_data={"a": float("nan")}),
        grpc.StatusCode.INVALID_ARGUMENT,
    )
    megabyte = b"a" * 1024 * 1024
    await _assert_refused(
        provider.upload(start, megabyte, megabyte, b"a"),
        grpc.StatusCode.RESOURCE_EXHAUSTED,
    )
    await _assert_refused(
        provider.bridge.UploadPayload(iter([pb2.UploadPayloadRequest(chunk=b"a")])),
        grpc.StatusCode.INVALID_ARGUMENT,
    )
    assert payloads.get_all_payloads() == []

    # As large as a payload can be.
    await provider.upload(start, megabyte, megabyte)


async def test_only_a_running_build_of_the_provider_can_upload(
    provider, connect_provider, generators, generator, payloads
):
    start = await _start_build_with_payload(generators, generator, provider)
    other = await connect_provider()

    for upload in (
        other.upload(start, b"a"),
        provider.upload(start, b"a", build_id="unknown"),
        provider.upload(start, b"a", payload_id="unknown"),
    ):
        await _assert_refused(upload, grpc.StatusCode.PERMISSION_DENIED)

    # An upload that is under way when the build ends.
    upload = provider.bridge.UploadPayload()
    await upload.write(
        pb2.UploadPayloadRequest(
            header=pb2.UploadPayloadHeader(
                session_id=provider.session_id,
                build_id=start.build_id,
                payload_id=start.payload_id,
            )
        )
    )
    await upload.write(pb2.UploadPayloadRequest(chunk=b"a"))
    await generators.cancel_agent_generator_by_agent_generator_id(
        agent_generator_id=generator.agent_generator_id
    )
    await upload.done_writing()
    await _assert_refused(upload, grpc.StatusCode.PERMISSION_DENIED)
    assert payloads.get_all_payloads() == []


async def test_a_template_has_to_stay_registered_for_an_upload(
    provider, generators, generator, templates
):
    start = await _start_build_with_payload(generators, generator, provider)
    await provider.send(unregister_template=pb2.UnregisterTemplate(label=LABEL))
    await _wait_for(lambda: templates.get_all_agent_templates() == [])

    await _assert_refused(
        provider.upload(start, b"a"), grpc.StatusCode.FAILED_PRECONDITION
    )
    assert generator.status.state is State.RUNNING


# ---- Disconnects ----


async def test_a_disconnect_ends_the_builds_of_the_provider(
    provider, generators, generator, templates
):
    await _start_build(generators, generator, provider)
    starting = _start(generators, _create(generators, templates))
    await provider.receive("start_build")

    await provider.disconnect()
    await _wait_for_end(generator)

    assert generator.status.state is State.ERRORED
    assert "disconnected" in generator.status.error.message
    with pytest.raises(AgentGeneratorStartError, match="disconnected"):
        await starting


async def test_a_generator_builds_again_after_its_provider_reconnects(
    provider, connect_provider, generators, generator, templates
):
    await provider.disconnect()
    await _wait_for(lambda: templates.get_all_agent_templates() == [])
    with pytest.raises(AgentGeneratorStartError, match=LABEL):
        await _start(generators, generator)
    AgentGeneratorModel(**generator.to_json())

    # The template has changed meanwhile, and the parameters no longer fit it.
    provider = await connect_provider()
    port = _option("port", True, pb2.VALUE_TYPE_INTEGER)
    assert (
        await provider.register(
            options=[HOST, JITTER, NOTE, port],
            build_steps=[pb2.BuildStepSpec(name="link")],
        )
    ).accepted
    with pytest.raises(AgentGeneratorStartError, match="port"):
        await _start(generators, generator)

    generators.update_agent_generator_by_agent_generator_id(
        agent_generator_id=generator.agent_generator_id, parameters={"port": 443}
    )
    starting = _start(generators, generator)
    start = await provider.receive("start_build")
    assert start.parameters["port"].primitive.integer_value == 443
    assert start.parameters["host"].primitive.string_value == "10.0.0.1"
    await provider.send(
        start_build_ack=pb2.StartBuildAck(build_id=start.build_id, accepted=True)
    )
    await starting
    assert [step.name for step in generator.agent_generator_build_steps] == ["link"]


async def test_a_generator_that_does_not_run_cannot_be_stopped(
    provider, generators, generator
):
    with pytest.raises(AgentGeneratorNotRunningError):
        await generators.stop_agent_generator_by_agent_generator_id(
            agent_generator_id=generator.agent_generator_id
        )


# ---- The whole server ----


async def test_shutdown_stops_a_build_while_its_provider_is_still_connected(
    tmp_path, open_channel
):
    port = unused_port()
    services = build_server_services(
        server_config=ServerConfigModel(
            local_host="127.0.0.1",
            local_port=0,
            # Keeps the extensions installed in `consortium/extensions` out.
            disabled_extension_types="all",
            grpc=GrpcConfigModel(enabled=True, local_port=port),
        ),
        logging_config=LoggingConfigModel(),
        server_data_directory=tmp_path,
    )
    generators = services.agent_generators_service
    accepting = None

    async def accept_stop(provider: _Provider, build_id: str) -> None:
        assert (await provider.receive("stop_build")).build_id == build_id
        await provider.send(
            stop_build_ack=pb2.StopBuildAck(build_id=build_id, accepted=True)
        )

    async def while_serving() -> None:
        nonlocal accepting
        await services.extensions_service.load_extension_from_directory(
            directory=pathlib.Path(__file__).parents[1]
            / "api_tests"
            / "mocks"
            / "mock_handler_1"
        )
        provider = _Provider(channel=await open_channel(port))
        await provider.send(
            hello=pb2.ProviderHello(provider_name="build-box", protocol_version="1.0")
        )
        await provider.receive("welcome")
        assert (await provider.register(agent_type="mock_alpha")).accepted
        generator = _create(generators, services.agent_templates_service)
        build_id = await _start_build(generators, generator, provider)
        accepting = asyncio.create_task(accept_stop(provider, build_id))

    async with asyncio.timeout(30):
        await run_server(
            server=Server(services=services),
            services=services,
            while_serving=while_serving,
        )

    await accepting
    (generator,) = generators.get_all_agent_generators()
    assert generator.status.state is State.STOPPED
    assert services.agent_templates_service.get_all_agent_templates() == []
