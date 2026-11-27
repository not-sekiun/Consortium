from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, create_autospec

import pytest

import consortium.client.repl_interface.base_interpreter as base_module
from consortium.client.client_websockets_events_api import WebsocketsEventsAPI
from consortium.client.interpreters.generators_interpreter import GeneratorsInterpreter
from consortium.client.interpreters.use_agent_template_interpreter import (
    UseAgentTemplateInterpreter,
)
from consortium.client.models.repl_state_model import ReplState
from consortium.client.repl_interface.autocompletes import Autocomplete
from consortium.client.repl_interface.completion_store import (
    CompletionCollection,
    CompletionStore,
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
    rest_api = SimpleNamespace(
        get_all_assets=AsyncMock(return_value=[]),
        get_all_artifacts=AsyncMock(return_value=[]),
        get_all_payloads=AsyncMock(return_value=[]),
        get_all_agents=AsyncMock(return_value=[]),
        get_all_agent_tasks=AsyncMock(return_value=[]),
        get_all_listeners=AsyncMock(return_value=[]),
        get_all_listener_templates=AsyncMock(return_value=[]),
        get_all_agent_generators=AsyncMock(return_value=generators),
        get_all_agent_templates=AsyncMock(return_value=templates),
    )
    websockets_api = create_autospec(WebsocketsEventsAPI, instance=True)
    websockets_api.connected = True
    session = SimpleNamespace(
        rest_api=rest_api,
        websockets_api=websockets_api,
        completion_store=CompletionStore(rest_api, websockets_api),
    )
    monkeypatch.setattr(base_module, "print_error", Mock())
    await session.completion_store.start()
    interpreter = (
        GeneratorsInterpreter(client_session=session, repl_state=ReplState())
        if shows_listing
        else UseAgentTemplateInterpreter(
            client_session=session,
            repl_state=ReplState(),
            agent_template=templates[0],
        )
    )

    try:
        try:
            await interpreter._enter()

            output = capsys.readouterr().out
            if shows_listing:
                assert "Agent Generators" in output
                assert "GenOne" in output
                assert "Agent Templates" in output
                assert "TplOne" in output
            else:
                assert output == ""

            await session.completion_store.wait_idle()
            resolutions = session.completion_store.get_resolutions(
                [
                    CompletionCollection.AGENT_GENERATORS,
                    CompletionCollection.AGENT_TEMPLATES,
                ]
            )
            assert resolutions[Autocomplete.AGENT_GENERATOR_ID] == ["gen-1"]
            assert resolutions[Autocomplete.AGENT_TEMPLATE_ID] == ["tpl-1"]
            base_module.print_error.assert_not_called()
            session.websockets_api.subscribe_to_events.assert_awaited_once()

            await interpreter._loop()
            assert capsys.readouterr().out == ""
        finally:
            await interpreter._exit()

        session.websockets_api.unsubscribe_from_events.assert_not_awaited()
        assert session.completion_store.is_active
        assert interpreter._event_handlers == {}
    finally:
        await session.completion_store.stop()
