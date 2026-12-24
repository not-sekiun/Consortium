import asyncio
from unittest.mock import MagicMock

import pytest

from consortium.framework._core.runnables import (
    State,
)
from consortium.framework.agents import (
    BaseAgentGenerator,
    BaseAgentGeneratorBuildStep,
    BaseAgentTemplate,
    BaseAgentType,
)
from consortium.framework.framework_exceptions.agent_generators_framework_exceptions import (
    AgentGeneratorFatalError,
    AgentGeneratorStopError,
)
from consortium.framework.signal_exceptions import (
    AgentGeneratorBuildStepRuntimeError,
    AgentGeneratorStopError as RefuseStop,
)

pytestmark = pytest.mark.anyio


class _ParkedBuildStep(BaseAgentGeneratorBuildStep):
    name = "Parked"
    description = "Signals that it is building, then parks until it is stopped."

    async def build(self, parameters: dict) -> None:
        self.environment.building.set()
        await self.stop_event.wait()


class _FailsWhenReleasedBuildStep(BaseAgentGeneratorBuildStep):
    name = "Fails when released"

    async def build(self, parameters: dict) -> None:
        self.environment.building.set()
        await self.environment.release.wait()
        raise self.environment.build_error


class _SlowFatalBuildStep(BaseAgentGeneratorBuildStep):
    """Crashes, then parks in on_fatal() until the test releases it."""

    name = "Slow fatal"
    description = "Raises from build(), then holds its runtime task in on_fatal()."

    async def build(self, parameters: dict) -> None:
        raise ValueError("build crashed")

    async def on_fatal(self, exc, phase) -> None:
        self.environment.in_on_fatal.set()
        await self.environment.release_on_fatal.wait()


class _AgentType(BaseAgentType):
    name = "lifecycle_agent_type"
    agent_capabilities = set()


class _Generator(BaseAgentGenerator):
    agent_generator_build_steps = [_ParkedBuildStep]


class _FailsWhenReleasedGenerator(BaseAgentGenerator):
    agent_generator_build_steps = [_FailsWhenReleasedBuildStep]


class _FailingCleanupGenerator(BaseAgentGenerator):
    """Records its build step's state when on_cancelled() runs, then fails the hook."""

    agent_generator_build_steps = [_ParkedBuildStep]

    async def on_cancelled(self) -> None:
        (build_step,) = self.agent_generator_build_steps
        self.environment.step_state_seen_by_on_cancelled = build_step.status.state
        raise RuntimeError("cleanup failed")


class _SlowFatalGenerator(BaseAgentGenerator):
    agent_generator_build_steps = [_SlowFatalBuildStep]


class _StopHookGenerator(BaseAgentGenerator):
    """Its on_stopped() fails or refuses, as the test sets on its environment."""

    agent_generator_build_steps = [_ParkedBuildStep]

    async def on_stopped(self) -> None:
        raise self.environment.on_stopped_raises


class _AgentTemplate(BaseAgentTemplate):
    label = "consortium.agents.lifecycle"
    name = "Lifecycle Agent"
    description = "Template whose generator parks in its only build step."
    version = "0.1.0"
    compatible_framework_version = ">=0.1.0a1"
    authors = {"test"}
    agent_generator = _Generator
    agent_type = _AgentType
    compatible_listener_types = set()
    options = set()


class _FailingCleanupAgentTemplate(_AgentTemplate):
    label = "consortium.agents.lifecycle_failing_cleanup"
    agent_generator = _FailingCleanupGenerator


class _FailsWhenReleasedAgentTemplate(_AgentTemplate):
    label = "consortium.agents.lifecycle_fails_when_released"
    agent_generator = _FailsWhenReleasedGenerator


class _SlowFatalAgentTemplate(_AgentTemplate):
    label = "consortium.agents.lifecycle_slow_fatal"
    agent_generator = _SlowFatalGenerator


class _StopHookAgentTemplate(_AgentTemplate):
    label = "consortium.agents.lifecycle_stop_hook"
    agent_generator = _StopHookGenerator


def _create_generator(template_class: type[BaseAgentTemplate]) -> BaseAgentGenerator:
    template = template_class()
    # The server binds its services onto a template when it loads it; the generator and
    # its build steps only need them to construct their payload service.
    template._services = MagicMock()
    return template.create_agent_generator(parameters={})


async def _generator_parked_in_its_build_step(
    template_class: type[BaseAgentTemplate],
) -> tuple[BaseAgentGenerator, BaseAgentGeneratorBuildStep]:
    generator = _create_generator(template_class)
    generator.environment.building = asyncio.Event()
    await generator.start()
    await asyncio.wait_for(generator.environment.building.wait(), timeout=5)
    (build_step,) = generator.agent_generator_build_steps
    assert build_step.status.state is State.RUNNING
    return generator, build_step


# CONTRACT: stopping or cancelling a generator also ends the build step it is running.
# The generator joins its build step through a shielded wait, so cancelling the generator
# alone leaves the step running in the background with a live runtime task.
@pytest.mark.parametrize(
    ("action", "expected_state"),
    [("stop", State.STOPPED), ("cancel", State.CANCELLED)],
)
async def test_ending_a_generator_ends_its_running_build_step(action, expected_state):
    generator, build_step = await _generator_parked_in_its_build_step(_AgentTemplate)

    await getattr(generator, action)()
    await asyncio.wait_for(generator.wait_until_stopped(), timeout=5)
    await asyncio.wait_for(build_step.wait_until_stopped(), timeout=5)

    assert generator.status.state is expected_state
    assert build_step.status.state is expected_state
    assert build_step._runtime_loop_task is None


# CONTRACT: a stopped generator stays stopped. Its build step only ends at the next chance it
# gets, and one that fails until then, like a compiler that is ended halfway, is not a
# failure of the generator.
@pytest.mark.parametrize(
    "error",
    [AgentGeneratorBuildStepRuntimeError("compiler exited 1"), ValueError("crashed")],
    ids=["errored", "fatal"],
)
async def test_a_build_step_that_fails_after_the_stop_leaves_the_generator_stopped(
    error,
):
    generator = _create_generator(_FailsWhenReleasedAgentTemplate)
    generator.environment.building = asyncio.Event()
    generator.environment.release = asyncio.Event()
    generator.environment.build_error = error
    (build_step,) = generator.agent_generator_build_steps
    await generator.start()
    await asyncio.wait_for(generator.environment.building.wait(), timeout=5)

    await generator.stop()
    generator.environment.release.set()
    await asyncio.wait_for(generator.wait_until_stopped(), timeout=5)

    assert build_step.status.state in (State.ERRORED, State.FATAL)
    assert generator.status.state is State.STOPPED
    assert generator.status.error is None


# CONTRACT: the build step is cancelled before on_cancelled() runs, so the hook never
# cleans up under a step that is still building, and a failing hook cannot leave the step
# running behind a FATAL generator that no longer accepts stop() or cancel().
async def test_cancel_ends_the_build_step_before_on_cancelled_runs():
    generator, build_step = await _generator_parked_in_its_build_step(
        _FailingCleanupAgentTemplate
    )

    with pytest.raises(AgentGeneratorFatalError):
        await generator.cancel()

    assert generator.environment.step_state_seen_by_on_cancelled is State.CANCELLED
    assert generator.status.state is State.FATAL
    assert build_step.status.state is State.CANCELLED
    assert build_step._runtime_loop_task is None


# CONTRACT: a build step that has already left RUNNING but is still unwinding (here in an
# async on_fatal()) cannot be cancelled, and cancel() waits for it to finish rather than
# returning with the step's runtime task still live.
async def test_cancel_waits_for_a_build_step_that_is_still_unwinding():
    generator = _create_generator(_SlowFatalAgentTemplate)
    generator.environment.in_on_fatal = asyncio.Event()
    generator.environment.release_on_fatal = asyncio.Event()
    (build_step,) = generator.agent_generator_build_steps
    await generator.start()
    await asyncio.wait_for(generator.environment.in_on_fatal.wait(), timeout=5)
    assert build_step.status.state is State.FATAL
    assert generator.status.state is State.RUNNING

    cancelling = asyncio.create_task(generator.cancel())
    await asyncio.sleep(0.05)
    assert not cancelling.done()

    generator.environment.release_on_fatal.set()
    await asyncio.wait_for(cancelling, timeout=5)

    assert generator.status.state is State.CANCELLED
    assert build_step._runtime_loop_task is None


# CONTRACT: a stop whose on_stopped() fails still stops the build step. The generator
# goes FATAL and no longer accepts stop() or cancel(), so nothing else could stop it.
async def test_a_failing_on_stopped_still_stops_the_build_step():
    generator, build_step = await _generator_parked_in_its_build_step(
        _StopHookAgentTemplate
    )
    generator.environment.on_stopped_raises = RuntimeError("cleanup failed")

    with pytest.raises(AgentGeneratorFatalError):
        await generator.stop()
    await asyncio.wait_for(build_step.wait_until_stopped(), timeout=5)

    assert generator.status.state is State.FATAL
    assert build_step.status.state is State.STOPPED
    assert build_step._runtime_loop_task is None


# CONTRACT: a stop refused by on_stopped() leaves the pipeline exactly as it was: the
# generator stays RUNNING and its build step keeps building.
async def test_a_refused_stop_leaves_the_build_step_running():
    generator, build_step = await _generator_parked_in_its_build_step(
        _StopHookAgentTemplate
    )
    generator.environment.on_stopped_raises = RefuseStop("not now")

    try:
        with pytest.raises(AgentGeneratorStopError):
            await generator.stop()

        assert generator.status.state is State.RUNNING
        assert build_step.status.state is State.RUNNING
    finally:
        await generator.cancel()


# CONTRACT: a generator stopped or cancelled straight after it starts, while its build
# step has been started but has not reached RUNNING, still ends that step. The step's own
# stop() and cancel() refuse a step that is not yet RUNNING.
@pytest.mark.parametrize(
    ("action", "expected_state"),
    [("stop", State.STOPPED), ("cancel", State.CANCELLED)],
)
async def test_ending_a_generator_just_started_ends_its_build_step(
    action, expected_state
):
    generator = _create_generator(_AgentTemplate)
    generator.environment.building = asyncio.Event()
    (build_step,) = generator.agent_generator_build_steps
    await generator.start()
    await generator.wait_until_started()
    assert build_step.status.state is State.STARTED

    await asyncio.wait_for(getattr(generator, action)(), timeout=5)
    await asyncio.wait_for(generator.wait_until_stopped(), timeout=5)
    await asyncio.wait_for(build_step.wait_until_stopped(), timeout=5)

    assert generator.status.state is expected_state
    assert build_step.status.state is expected_state


# CONTRACT: a start() racing a stop waits until the stop has ended the build step. The
# step is ended under the lifecycle lock, so the new run cannot find it still live (and
# go FATAL resetting it), nor have its own step stopped by the old stop.
async def test_a_start_racing_a_stop_waits_for_its_build_step_to_end():
    generator = _create_generator(_AgentTemplate)
    generator.environment.building = asyncio.Event()
    (build_step,) = generator.agent_generator_build_steps
    await generator.start()
    await generator.wait_until_started()
    # The stop has to wait for this step's start to conclude before it can stop it.
    assert build_step.status.state is State.STARTED

    stopping = asyncio.ensure_future(generator.stop())
    restarting = asyncio.ensure_future(generator.start())
    await asyncio.wait_for(stopping, timeout=5)
    await asyncio.wait_for(restarting, timeout=5)
    try:
        # The new run gets its build step building again.
        await asyncio.wait_for(
            _until(
                lambda: (
                    generator.status.state is State.RUNNING
                    and build_step.status.state is State.RUNNING
                )
            ),
            timeout=5,
        )
    finally:
        if generator.status.state is State.RUNNING:
            await generator.cancel()


async def _until(condition) -> None:
    while not condition():
        await asyncio.sleep(0.01)
