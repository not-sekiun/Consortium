import asyncio
import uuid
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from consortium.api.models.agent_generator_models import AgentGeneratorModel
from consortium.api.models.enums import EventType, State
from consortium.framework.agents import (
    BaseAgentGenerator,
    BaseAgentGeneratorBuildStep,
    BaseAgentTemplate,
)
from consortium.framework.framework_exceptions.agent_generators_framework_exceptions import (
    AgentGeneratorAlreadyRunningError,
)
from consortium.framework.options import SingleValueOption
from consortium.framework.service_exceptions.agent_generators_service_exceptions import (
    AgentGeneratorAlreadyExistsError,
    InvalidAgentGeneratorParameterValueError,
)
from consortium.framework.signal_exceptions import (
    AgentGeneratorBuildStepRuntimeError as SignalBuildStepRuntimeError,
)
from consortium.server.models.server_models import ExtensionTimeoutsConfigModel
from consortium.server.services.agent_generators_service import AgentGeneratorsService
from tests.extension_services_helpers import make_extension_services
from tests.services_tests.conftest import (
    RecordingEventsService,
    flush_background_tasks,
)

pytestmark = pytest.mark.anyio

# `create` used to write into the registry unconditionally while `add` guarded against a
# duplicate ID, so the two registration paths enforced different invariants: a colliding
# ID silently replaced a live generator instead of being rejected.


@pytest.fixture
def templates():
    # The agent templates service, with one template that creates whichever generator
    # a test puts in `next_generator`.
    templates = MagicMock(spec=["get_agent_template_by_agent_template_id"])
    templates.next_generator = None
    template = MagicMock(spec=["create_agent_generator"])
    template.create_agent_generator.side_effect = lambda **_: templates.next_generator
    templates.get_agent_template_by_agent_template_id.return_value = template
    return templates


@pytest.fixture
def service(templates):
    return AgentGeneratorsService(
        agent_templates_service=templates,
        events_service=RecordingEventsService(),
        extension_timeouts=ExtensionTimeoutsConfigModel(),
    )


def _generator(agent_generator_id: uuid.UUID | None = None):
    generator_id = agent_generator_id or uuid.uuid4()
    return SimpleNamespace(
        agent_generator_id=generator_id,
        to_json=lambda: {"agent_generator_id": str(generator_id)},
    )


def _create(service):
    return service.create_agent_generator_from_agent_template_by_agent_template_id(
        agent_template_id=uuid.uuid4(), parameters={}
    )


async def test_a_created_generator_is_registered(service, templates):
    templates.next_generator = generator = _generator()

    assert _create(service) is generator
    assert (
        service.get_agent_generator_by_agent_generator_id(
            agent_generator_id=generator.agent_generator_id
        )
        is generator
    )


async def test_creating_a_generator_with_a_live_id_is_refused(service, templates):
    existing = _generator()
    service.add_agent_generator(agent_generator=existing)
    templates.next_generator = _generator(existing.agent_generator_id)

    with pytest.raises(AgentGeneratorAlreadyExistsError):
        _create(service)

    assert service.get_all_agent_generators() == [existing]


class _RuntimeErrorBuildStep(BaseAgentGeneratorBuildStep):
    name = "Compile"
    description = "Fails with a build-step runtime signal error."

    async def build(self, parameters: dict) -> None:
        raise SignalBuildStepRuntimeError(
            message="Compiler exited with status 1.",
            detail={"exit_code": 1},
        )


class _FatalBuildStep(BaseAgentGeneratorBuildStep):
    name = "Package"
    description = "Fails with an unhandled exception."

    async def build(self, parameters: dict) -> None:
        raise ValueError("unexpected packaging failure")


class _QuickBuildStep(BaseAgentGeneratorBuildStep):
    name = "Copy"
    description = "Succeeds."

    async def build(self, parameters: dict) -> None:
        pass


class _ErroredGenerator(BaseAgentGenerator):
    agent_generator_build_steps = [_RuntimeErrorBuildStep]


class _FatalBuildStepGenerator(BaseAgentGenerator):
    agent_generator_build_steps = [_FatalBuildStep]


class _CustomOnErroredGenerator(_ErroredGenerator):
    """Overrides `on_errored` without calling `super().on_errored(error)`."""

    async def on_errored(self, error) -> None:
        self.environment.custom_on_errored_called = True


class _FailingOnErroredGenerator(_ErroredGenerator):
    """Raises an unhandled exception from `on_errored`."""

    async def on_errored(self, error) -> None:
        raise RuntimeError("on_errored crashed")


class _CompletingGenerator(BaseAgentGenerator):
    agent_generator_build_steps = [_QuickBuildStep]


class _FatalGenerator(_CompletingGenerator):
    async def on_completed(self) -> None:
        raise ValueError("unhandled crash")


class _SlowHooksGenerator(_CompletingGenerator):
    async def on_started(self) -> None:
        await self.environment.go_on.wait()


class _AgentTemplate(BaseAgentTemplate):
    label = "consortium.agents.runtime_error_test"
    name = "Runtime Error Test Agent"
    description = "Template for testing AGENT_GENERATOR_RUNTIME_ERRORED events."
    version = "0.1.0"
    compatible_framework_version = ">=0.1.0a1"
    authors = {"test"}
    agent_generator = _ErroredGenerator
    agent_type = "runtime_error_agent_type"
    compatible_listener_types = set()
    options = set()


class _FatalBuildStepAgentTemplate(_AgentTemplate):
    label = "consortium.agents.fatal_step_runtime_error_test"
    agent_generator = _FatalBuildStepGenerator


class _CustomOnErroredAgentTemplate(_AgentTemplate):
    label = "consortium.agents.custom_on_errored_test"
    agent_generator = _CustomOnErroredGenerator


class _FailingOnErroredAgentTemplate(_AgentTemplate):
    label = "consortium.agents.failing_on_errored_test"
    agent_generator = _FailingOnErroredGenerator


class _CompletingAgentTemplate(_AgentTemplate):
    label = "consortium.agents.completing_test"
    agent_generator = _CompletingGenerator


class _FatalAgentTemplate(_AgentTemplate):
    label = "consortium.agents.fatal_test"
    agent_generator = _FatalGenerator


class _SlowHooksAgentTemplate(_AgentTemplate):
    label = "consortium.agents.slow_hooks_test"
    agent_generator = _SlowHooksGenerator


def _make_agent_template(
    template_cls: type[BaseAgentTemplate],
) -> BaseAgentTemplate:
    template = template_cls()
    template._services = make_extension_services()
    return template


def _make_generator_service(
    template: BaseAgentTemplate,
) -> tuple[AgentGeneratorsService, RecordingEventsService]:
    templates_service = MagicMock(spec=["get_agent_template_by_agent_template_id"])
    templates_service.get_agent_template_by_agent_template_id.return_value = template
    events_service = RecordingEventsService()
    return (
        AgentGeneratorsService(
            agent_templates_service=templates_service,
            events_service=events_service,
            extension_timeouts=ExtensionTimeoutsConfigModel(),
        ),
        events_service,
    )


@pytest.mark.parametrize(
    ("template_cls", "expected_step_name"),
    [
        (_AgentTemplate, "Compile"),
        (_FatalBuildStepAgentTemplate, "Package"),
    ],
)
async def test_agent_generator_runtime_error_emits_event_once_with_errored_payload(
    template_cls, expected_step_name
):
    template = _make_agent_template(template_cls)
    service, events_service = _make_generator_service(template)

    generator = service.create_agent_generator_from_agent_template_by_agent_template_id(
        agent_template_id=uuid.uuid4(),
        parameters={},
        name="err-generator",
    )
    await service.start_agent_generator_by_agent_generator_id(
        generator.agent_generator_id
    )
    await asyncio.wait_for(generator.wait_until_stopped(), timeout=5)
    await flush_background_tasks()

    assert generator.status.state is State.ERRORED
    errored_events = events_service.events_of_type(
        EventType.AGENT_GENERATOR_RUNTIME_ERRORED
    )
    assert len(errored_events) == 1
    event = errored_events[0]
    assert expected_step_name in event.message
    model = AgentGeneratorModel.model_validate(event.data)
    assert str(model.agent_generator_id) == str(generator.agent_generator_id)
    assert model.status.state is State.ERRORED
    assert model.status.error is not None
    assert model.status.error.code == "AGENT_GENERATOR_RUNTIME_ERROR"
    assert model.status.error.detail == {
        "errored_agent_generator_build_steps": [expected_step_name]
    }


async def test_agent_generator_runtime_error_event_fires_when_on_errored_is_overridden():
    template = _make_agent_template(_CustomOnErroredAgentTemplate)
    service, events_service = _make_generator_service(template)

    generator = service.create_agent_generator_from_agent_template_by_agent_template_id(
        agent_template_id=uuid.uuid4(),
        parameters={},
    )
    await service.start_agent_generator_by_agent_generator_id(
        generator.agent_generator_id
    )
    await asyncio.wait_for(generator.wait_until_stopped(), timeout=5)
    await flush_background_tasks()

    assert generator.environment.custom_on_errored_called is True
    errored_events = events_service.events_of_type(
        EventType.AGENT_GENERATOR_RUNTIME_ERRORED
    )
    assert len(errored_events) == 1
    model = AgentGeneratorModel.model_validate(errored_events[0].data)
    assert model.status.state is State.ERRORED


async def test_agent_generator_runtime_error_event_fires_even_if_on_errored_crashes():
    template = _make_agent_template(_FailingOnErroredAgentTemplate)
    service, events_service = _make_generator_service(template)

    generator = service.create_agent_generator_from_agent_template_by_agent_template_id(
        agent_template_id=uuid.uuid4(),
        parameters={},
    )
    await service.start_agent_generator_by_agent_generator_id(
        generator.agent_generator_id
    )
    await asyncio.wait_for(generator.wait_until_stopped(), timeout=5)
    await flush_background_tasks()

    assert generator.status.state is State.FATAL
    errored_events = events_service.events_of_type(
        EventType.AGENT_GENERATOR_RUNTIME_ERRORED
    )
    assert len(errored_events) == 1
    model = AgentGeneratorModel.model_validate(errored_events[0].data)
    assert model.status.state is State.ERRORED
    assert model.status.error is not None
    assert model.status.error.code == "AGENT_GENERATOR_RUNTIME_ERROR"


async def test_added_agent_generator_emits_runtime_error_on_repeated_runs_until_removed():
    template = _make_agent_template(_AgentTemplate)
    service, events_service = _make_generator_service(template)
    generator = template.create_agent_generator(parameters={})
    service.add_agent_generator(generator)

    for expected_count in (1, 2):
        await service.start_agent_generator_by_agent_generator_id(
            generator.agent_generator_id
        )
        await asyncio.wait_for(generator.wait_until_stopped(), timeout=5)
        await flush_background_tasks()
        assert (
            len(
                events_service.events_of_type(EventType.AGENT_GENERATOR_RUNTIME_ERRORED)
            )
            == expected_count
        )

    service.remove_agent_generator_by_agent_generator_id(generator.agent_generator_id)
    await generator.start()
    await asyncio.wait_for(generator.wait_until_stopped(), timeout=5)
    await flush_background_tasks()
    assert (
        len(events_service.events_of_type(EventType.AGENT_GENERATOR_RUNTIME_ERRORED))
        == 2
    )


@pytest.mark.parametrize(
    ("template_cls", "event_type", "state", "message"),
    [
        (
            _FatalAgentTemplate,
            EventType.AGENT_GENERATOR_FATAL,
            State.FATAL,
            "unhandled crash",
        ),
        (
            _CompletingAgentTemplate,
            EventType.AGENT_GENERATOR_COMPLETED,
            State.COMPLETED,
            "Completed agent generator",
        ),
    ],
)
async def test_an_agent_generator_that_crashes_or_completes_emits_its_event(
    template_cls, event_type, state, message
):
    service, events_service = _make_generator_service(
        _make_agent_template(template_cls)
    )
    generator = service.create_agent_generator_from_agent_template_by_agent_template_id(
        agent_template_id=uuid.uuid4(), parameters={}
    )

    await service.start_agent_generator_by_agent_generator_id(
        generator.agent_generator_id
    )
    await asyncio.wait_for(generator.wait_until_stopped(), timeout=5)
    await flush_background_tasks()

    assert (
        events_service.events_of_type(EventType.AGENT_GENERATOR_RUNTIME_ERRORED) == []
    )
    [event] = events_service.events_of_type(event_type)
    assert message in event.message
    assert AgentGeneratorModel.model_validate(event.data).status.state is state


async def test_an_agent_generator_that_is_starting_is_not_changed_or_removed():
    service, _ = _make_generator_service(_make_agent_template(_SlowHooksAgentTemplate))
    generator = service.create_agent_generator_from_agent_template_by_agent_template_id(
        agent_template_id=uuid.uuid4(), parameters={}
    )
    generator_id = generator.agent_generator_id
    generator.environment.go_on = asyncio.Event()
    start = asyncio.create_task(
        service.start_agent_generator_by_agent_generator_id(generator_id)
    )
    await asyncio.sleep(0)
    assert generator.status.state is State.STARTED

    with pytest.raises(AgentGeneratorAlreadyRunningError):
        service.remove_agent_generator_by_agent_generator_id(generator_id)
    with pytest.raises(AgentGeneratorAlreadyRunningError):
        service.update_agent_generator_by_agent_generator_id(
            generator_id, parameters={}
        )

    generator.environment.go_on.set()
    await asyncio.wait_for(start, timeout=5)
    await asyncio.wait_for(generator.wait_until_stopped(), timeout=5)
    service.remove_agent_generator_by_agent_generator_id(generator_id)


async def test_updating_agent_generator_rejects_none_for_optional_option_with_default():
    class _OptionalDefaultsTemplate(_CompletingAgentTemplate):
        label = "tests.optional_defaults_agent"
        options = {
            SingleValueOption(
                "with_default", required=False, default_value=1.0, value_type=float
            ),
            SingleValueOption(
                "without_default", required=False, default_value=None, value_type=str
            ),
        }

    service, _ = _make_generator_service(
        _make_agent_template(_OptionalDefaultsTemplate)
    )
    generator = service.create_agent_generator_from_agent_template_by_agent_template_id(
        agent_template_id=uuid.uuid4(),
        parameters={"without_default": "initial"},
    )

    updated = service.update_agent_generator_by_agent_generator_id(
        generator.agent_generator_id,
        parameters={"without_default": None},
    )
    assert updated.parameters == {"with_default": 1.0, "without_default": None}

    with pytest.raises(InvalidAgentGeneratorParameterValueError):
        service.update_agent_generator_by_agent_generator_id(
            generator.agent_generator_id,
            parameters={"with_default": None},
        )
