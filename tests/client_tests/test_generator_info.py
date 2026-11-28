from io import StringIO
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from rich.console import Console

import consortium.client.commands.generators_interpreter_commands.generator_info as generator_info_module
from consortium.client.commands.generators_interpreter_commands.generator_info import (
    GeneratorInfoCommand,
)
from consortium.client.models.interpreter_signal_models import ContinueSignal

pytestmark = pytest.mark.anyio


@pytest.fixture(scope="session")
def anyio_backend():
    return "asyncio"


def _make_agent_generator(
    *,
    build_steps: list[dict],
    status: dict | None = None,
) -> dict:
    return {
        "agent_generator_id": "gen-1",
        "name": "TestGenerator",
        "description": "Builds test agents",
        "agent_type": {"name": "TestAgent"},
        "compatible_listener_types": ["HTTP"],
        "status": status or {"state": "INITIALIZED", "error": None},
        "datetime_created": "2026-11-25T00:00:00+00:00",
        "agent_generator_build_steps": build_steps,
        "parameters": {"host": "127.0.0.1"},
        "creating_agent_template": {
            "name": "TestTemplate",
            "agent_template_id": "tpl-1",
        },
        "event_log": {"total_count": 0, "entries": []},
    }


def _make_context(
    rest_api: SimpleNamespace,
    *,
    agent_generator_id: str = "gen-1",
    limit: int | None = None,
    offset: int | None = None,
) -> SimpleNamespace:
    return SimpleNamespace(
        parsed_args=SimpleNamespace(
            agent_generator_id=[agent_generator_id],
            limit=limit,
            offset=offset,
        ),
        client_session=SimpleNamespace(rest_api=rest_api),
    )


async def test_generator_info_handles_empty_build_steps(monkeypatch):
    agent_generator = _make_agent_generator(build_steps=[])
    rest_api = SimpleNamespace(
        get_agent_generator_by_agent_generator_id=AsyncMock(
            return_value=agent_generator
        ),
    )
    console = Console(file=StringIO(), width=120, record=True)
    monkeypatch.setattr(generator_info_module, "console", console)

    signal = await GeneratorInfoCommand().run(_make_context(rest_api))

    output = console.export_text()
    assert isinstance(signal, ContinueSignal)
    assert "Agent Generator Information" in output
    assert "Agent Generator Build Steps Information" in output
    assert "Agent Generator Event Log" in output
    assert "Agent Generator Build Step Errors" not in output
    assert "0s" in output
    rest_api.get_agent_generator_by_agent_generator_id.assert_awaited_once_with(
        agent_generator_id="gen-1",
        limit=None,
        offset=None,
    )


@pytest.mark.parametrize(
    "first_datetime_started",
    [None, "2026-11-25T00:05:00+00:00"],
)
async def test_generator_info_formats_elapsed_time_and_forwards_pagination(
    monkeypatch, first_datetime_started
):
    build_steps = [
        {
            "name": "Prepare",
            "description": "Prepare build environment",
            "status": {"state": "COMPLETED", "error": None},
            "datetime_started": first_datetime_started,
            "time_elapsed_in_seconds": 60,
        },
        {
            "name": "Compile",
            "description": "Compile payload",
            "status": {"state": "COMPLETED", "error": None},
            "datetime_started": "2026-11-25T00:06:00+00:00",
            "time_elapsed_in_seconds": 60,
        },
    ]
    agent_generator = _make_agent_generator(
        build_steps=build_steps,
        status={"state": "COMPLETED", "error": None},
    )
    rest_api = SimpleNamespace(
        get_agent_generator_by_agent_generator_id=AsyncMock(
            return_value=agent_generator
        ),
    )
    console = Console(file=StringIO(), width=120, record=True)
    monkeypatch.setattr(generator_info_module, "console", console)

    signal = await GeneratorInfoCommand().run(
        _make_context(rest_api, limit=20, offset=-5)
    )

    output = console.export_text()
    assert isinstance(signal, ContinueSignal)
    assert "Total Build Time Elapsed" in output
    assert "2m" in output
    if first_datetime_started is None:
        assert "2026-11-25 00:05:00" not in output
    else:
        assert "2026-11-25 00:05:00" in output
    rest_api.get_agent_generator_by_agent_generator_id.assert_awaited_once_with(
        agent_generator_id="gen-1",
        limit=20,
        offset=-5,
    )


async def test_generator_info_renders_build_step_errors_panel(monkeypatch):
    build_steps = [
        {
            "name": "Prepare",
            "description": "Prepare build environment",
            "status": {"state": "COMPLETED", "error": None},
            "datetime_started": "2026-11-25T00:05:00+00:00",
            "time_elapsed_in_seconds": 10,
        },
        {
            "name": "Compile",
            "description": "Compile payload",
            "status": {
                "state": "ERRORED",
                "error": {"message": "Compiler failed with exit code 1"},
            },
            "datetime_started": "2026-11-25T00:05:10+00:00",
            "time_elapsed_in_seconds": 5,
        },
    ]
    agent_generator = _make_agent_generator(
        build_steps=build_steps,
        status={
            "state": "ERRORED",
            "error": {"message": "Build step failed"},
        },
    )
    rest_api = SimpleNamespace(
        get_agent_generator_by_agent_generator_id=AsyncMock(
            return_value=agent_generator
        ),
    )
    console = Console(file=StringIO(), width=120, record=True)
    monkeypatch.setattr(generator_info_module, "console", console)

    signal = await GeneratorInfoCommand().run(_make_context(rest_api))

    output = console.export_text()
    assert isinstance(signal, ContinueSignal)
    assert "Agent Generator Build Step Errors" in output
    assert "(#2) Compile:" in output
    assert "Compiler failed with exit code 1" in output


async def test_generator_info_errors_panel_renders_markup_literals(monkeypatch):
    adversarial = "[/][bold red]pwn[/] :smile: C:\\Temp\\"
    build_steps = [
        {
            "name": f"Compile {adversarial}",
            "description": "Compile payload",
            "status": {
                "state": "ERRORED",
                "error": {"message": f"Err {adversarial}"},
            },
            "datetime_started": "2026-11-25T00:05:10+00:00",
            "time_elapsed_in_seconds": 5,
        },
    ]
    agent_generator = _make_agent_generator(
        build_steps=build_steps,
        status={"state": "ERRORED", "error": {"message": adversarial}},
    )
    rest_api = SimpleNamespace(
        get_agent_generator_by_agent_generator_id=AsyncMock(
            return_value=agent_generator
        ),
    )
    console = Console(
        file=StringIO(),
        width=200,
        height=50,
        record=True,
        emoji=False,
        legacy_windows=False,
    )
    monkeypatch.setattr(generator_info_module, "console", console)

    await GeneratorInfoCommand().run(_make_context(rest_api))

    output = console.export_text()
    assert f"(#1) Compile {adversarial}:" in output
    assert f"Err {adversarial}" in output
    assert "C:\\Temp\\\\" not in output
    assert "😄" not in output
