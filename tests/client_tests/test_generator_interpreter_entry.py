from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

import consortium.client.repl_interface.base_interpreter as base_module
from consortium.client.interpreters.generators_interpreter import GeneratorsInterpreter
from consortium.client.interpreters.use_agent_template_interpreter import (
    UseAgentTemplateInterpreter,
)
from consortium.client.models.interpreter_context_models import (
    BaseInterpreterContext,
    UseAgentTemplateInterpreterContext,
)

pytestmark = pytest.mark.anyio


@pytest.fixture(scope="session")
def anyio_backend():
    return "asyncio"


@pytest.mark.parametrize(
    ("interpreter_type", "shows_listing"),
    [(GeneratorsInterpreter, True), (UseAgentTemplateInterpreter, False)],
)
async def test_generator_entry_displays_lists_only_in_generator_context(
    interpreter_type, shows_listing, monkeypatch, capsys
):
    generators = [
        {
            "agent_generator_id": "gen-1",
            "agent_type": {"name": "TypeOne"},
            "name": "GenOne",
            "agent_generator_build_steps": [],
            "status": {"state": "COMPLETED"},
            "parameters": {"retry_count": 3},
        }
    ]
    templates = [
        {
            "agent_template_id": "tpl-1",
            "agent_type": {"name": "TypeOne"},
            "name": "TplOne",
            "options": {},
        }
    ]
    session = SimpleNamespace(
        rest_api=SimpleNamespace(
            get_all_assets=AsyncMock(return_value=[]),
            get_all_artifacts=AsyncMock(return_value=[]),
            get_all_payloads=AsyncMock(return_value=[]),
            get_all_agent_generators=AsyncMock(return_value=generators),
            get_all_agent_templates=AsyncMock(return_value=templates),
        ),
        websockets_api=SimpleNamespace(
            connected=True,
            subscribe_to_events=AsyncMock(),
            unsubscribe_from_events=AsyncMock(),
        ),
    )
    monkeypatch.setattr(base_module, "PromptSession", Mock())
    monkeypatch.setattr(base_module, "print_error", Mock())
    context = (
        BaseInterpreterContext()
        if shows_listing
        else UseAgentTemplateInterpreterContext(agent_template=templates[0])
    )
    interpreter = interpreter_type(client_session=session, interpreter_context=context)

    try:
        await interpreter._enter()
        await interpreter._completion_view.wait_idle()

        output = capsys.readouterr().out
        if shows_listing:
            assert "Agent Generators" in output
            assert "GenOne" in output
            assert "Agent Templates" in output
            assert "TplOne" in output
        else:
            assert output == ""
        assert interpreter._completion_data.rows("agent_generators") == generators
        assert interpreter._completion_data.rows("agent_templates") == templates
        base_module.print_error.assert_not_called()
        session.websockets_api.subscribe_to_events.assert_awaited_once()

        await interpreter._loop()
        assert capsys.readouterr().out == ""
    finally:
        await interpreter._exit()

    session.websockets_api.unsubscribe_from_events.assert_awaited_once()
    assert interpreter._completion_view is None
    assert interpreter._event_subscriptions == []
