import asyncio
from argparse import ArgumentParser
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from prompt_toolkit.completion import CompleteEvent
from prompt_toolkit.document import Document
from pydantic import SecretStr

import consortium.client.client_session as session_module
import consortium.client.interpreters.agents_interpreter as agents_module
import consortium.client.repl_interface.base_interpreter as base_interpreter_module
from consortium.client.client_session import ClientSession
from consortium.client.exceptions.rest_api_exceptions import RestAPIOperationError
from consortium.client.interpreters.agents_interpreter import AgentsInterpreter
from consortium.client.interpreters.generators_interpreter import GeneratorsInterpreter
from consortium.client.interpreters.home_interpreter import HomeInterpreter
from consortium.client.interpreters.interact_agent_interpreter import (
    InteractAgentInterpreter,
)
from consortium.client.interpreters.listeners_interpreter import ListenersInterpreter
from consortium.client.interpreters.use_agent_template_interpreter import (
    UseAgentTemplateInterpreter,
)
from consortium.client.interpreters.use_listener_template_interpreter import (
    UseListenerTemplateInterpreter,
)
from consortium.client.models.context_models import ConnectedContext
from consortium.client.models.interpreter_signal_models import ContinueSignal
from consortium.client.models.repl_state_model import ReplState
from consortium.client.repl_interface.autocompletes import Autocomplete
from consortium.client.repl_interface.base_command import BaseConnectedCommand
from tests.client_tests.conftest import make_rest_stub

pytestmark = pytest.mark.anyio


class _Events:
    def __init__(self):
        self.connected = False
        self.running = False
        self.handlers = {}
        self.subscribe_calls = []
        self.unsubscribe_calls = []

    async def connect(self, rest_api=None):
        self.connected = True
        self.running = True

    async def close(self):
        self.connected = False
        self.running = False
        self.handlers.clear()

    async def subscribe_to_events(self, event_handlers):
        self.subscribe_calls.append(tuple(event_handlers))
        for event_type, handler in event_handlers.items():
            self.handlers.setdefault(event_type, []).append(handler)

    async def unsubscribe_from_events(self, event_handlers):
        self.unsubscribe_calls.append(tuple(event_handlers))
        for event_type, handler in event_handlers.items():
            self.handlers[event_type].remove(handler)
            if not self.handlers[event_type]:
                del self.handlers[event_type]

    async def emit(self, event_type, data=None):
        for handler in tuple(self.handlers.get(event_type, [])):
            await handler({"type": event_type, "data": data})


@pytest.fixture
async def session(monkeypatch):
    monkeypatch.setattr(session_module, "print_error", Mock())
    rest_api = make_rest_stub(
        json_web_token="token",
        connect=AsyncMock(),
        close=AsyncMock(),
        disconnect=AsyncMock(),
    )
    websockets_api = _Events()
    monkeypatch.setattr(session_module, "RestAPI", Mock(return_value=rest_api))
    monkeypatch.setattr(
        session_module, "WebsocketsEventsAPI", Mock(return_value=websockets_api)
    )
    client_session = ClientSession(
        username="user",
        password=SecretStr("password"),
        remote_host="localhost",
        remote_port=9999,
    )
    yield client_session
    if client_session.connected:
        await client_session.disconnect()
    else:
        await client_session.close()


def _build_interpreter(interpreter_type, session):
    if interpreter_type is InteractAgentInterpreter:
        return InteractAgentInterpreter(
            client_session=session,
            repl_state=ReplState(),
            agent={
                "name": "agent",
                "agent_id": "agent",
                "agent_type": {"agent_capabilities": {}},
            },
        )
    if interpreter_type is UseAgentTemplateInterpreter:
        return UseAgentTemplateInterpreter(
            client_session=session,
            repl_state=ReplState(),
            agent_template={
                "name": "template",
                "agent_template_id": "template",
                "options": {"sleep": {"default_value": 5}},
            },
        )
    if interpreter_type is UseListenerTemplateInterpreter:
        return UseListenerTemplateInterpreter(
            client_session=session,
            repl_state=ReplState(),
            listener_template={
                "name": "template",
                "listener_template_id": "template",
                "options": {"port": {"default_value": 8080}},
            },
        )
    return interpreter_type(client_session=session, repl_state=ReplState())


async def _completions_for(interpreter, text: str) -> set[str]:
    return {
        completion.text
        async for completion in interpreter.completer.get_completions_async(
            Document(text), CompleteEvent()
        )
    }


@pytest.mark.parametrize(
    ("interpreter_type", "failing_method", "prompt_prefix"),
    [
        (HomeInterpreter, "get_all_assets", "asset info "),
        (AgentsInterpreter, "get_all_agent_tasks", "task info "),
        (InteractAgentInterpreter, "get_all_agents", "info "),
        (ListenersInterpreter, "get_all_artifacts", "artifact info "),
        (GeneratorsInterpreter, "get_all_payloads", "payload info "),
        (UseAgentTemplateInterpreter, "get_all_agent_templates", "use "),
        (UseListenerTemplateInterpreter, "get_all_listener_templates", "use "),
    ],
)
async def test_completion_fetch_failures_do_not_block_entry_or_crash_completion(
    session, interpreter_type, failing_method, prompt_prefix
):
    error = RestAPIOperationError(503, "UNAVAILABLE", "Try later", None)
    getattr(session.rest_api, failing_method).side_effect = error
    await asyncio.wait_for(session.connect(), timeout=1)
    interpreter = _build_interpreter(interpreter_type, session)

    await asyncio.wait_for(interpreter._enter(), timeout=1)
    await interpreter._loop()
    # No completion fetch runs until the user actually requests completions.
    session_module.print_error.assert_not_called()

    assert await _completions_for(interpreter, prompt_prefix) == set()
    session_module.print_error.assert_called_once()
    assert session_module.print_error.call_args.kwargs["exc"] is error

    await interpreter._exit()
    await session.disconnect()
    assert session.websockets_api.handlers == {}


async def test_slow_on_demand_completion_cancels_cleanly_on_disconnect(session):
    fetching = asyncio.Event()
    cancelled = asyncio.Event()

    async def fetch():
        fetching.set()
        try:
            await asyncio.Future()
        finally:
            cancelled.set()

    session.rest_api.get_all_assets.side_effect = fetch
    await asyncio.wait_for(session.connect(), timeout=1)
    interpreter = HomeInterpreter(client_session=session, repl_state=ReplState())

    await asyncio.wait_for(interpreter._enter(), timeout=1)
    await interpreter._loop()

    completion_task = asyncio.create_task(_completions_for(interpreter, "asset info "))
    await fetching.wait()
    await interpreter._exit()

    # Leaving an interpreter keeps the session store fetch alive until disconnect.
    assert not cancelled.is_set()

    await session.disconnect()
    assert cancelled.is_set()
    assert session.websockets_api.handlers == {}
    await asyncio.gather(completion_task, return_exceptions=True)


async def test_interaction_agent_ids_follow_registration_deregistration_and_deletion(
    session,
):
    await session.connect()
    interpreter = _build_interpreter(InteractAgentInterpreter, session)
    await interpreter._enter()
    assert {
        "AGENT_REGISTERED",
        "AGENT_DEREGISTERED",
        "AGENT_DELETED",
    } <= session.websockets_api.handlers.keys()

    session.rest_api.get_all_agents.return_value = [{"agent_id": "other"}]
    await session.websockets_api.emit("AGENT_REGISTERED", {"agent_id": "other"})
    assert await _completions_for(interpreter, "info ") == {"other"}

    session.rest_api.get_all_agents.return_value = []
    await session.websockets_api.emit("AGENT_DEREGISTERED", {"agent_id": "other"})
    assert await _completions_for(interpreter, "info ") == set()

    session.rest_api.get_all_agents.return_value = [{"agent_id": "returned"}]
    await session.websockets_api.emit("AGENT_REGISTERED", {"agent_id": "returned"})
    assert await _completions_for(interpreter, "info ") == {"returned"}

    session.rest_api.get_all_agents.return_value = []
    await session.websockets_api.emit("AGENT_DELETED", {"agent_id": "returned"})
    assert await _completions_for(interpreter, "info ") == set()
    await interpreter._exit()


@pytest.mark.parametrize(
    ("interpreter_type", "fetch_methods"),
    [
        (AgentsInterpreter, ("get_all_agents",)),
        (ListenersInterpreter, ("get_all_listeners", "get_all_listener_templates")),
        (
            GeneratorsInterpreter,
            ("get_all_agent_generators", "get_all_agent_templates"),
        ),
    ],
)
async def test_initial_lists_always_fetch_fresh_on_entry(
    session, interpreter_type, fetch_methods
):
    await session.connect()

    first = _build_interpreter(interpreter_type, session)
    await first._enter()
    await first._exit()

    for method in fetch_methods:
        getattr(session.rest_api, method).reset_mock()

    second = _build_interpreter(interpreter_type, session)
    await second._enter()

    for method in fetch_methods:
        assert getattr(session.rest_api, method).await_count == 1
    session_module.print_error.assert_not_called()
    await second._exit()


async def test_session_snapshots_survive_navigation_and_failed_reload(session):
    session.rest_api.get_all_assets.return_value = [{"resource_id": "existing"}]
    await session.connect()

    first = HomeInterpreter(client_session=session, repl_state=ReplState())
    await first._enter()
    assert await _completions_for(first, "asset info ") == {"existing"}
    await first._exit()

    session.rest_api.get_all_assets.side_effect = RestAPIOperationError(
        503, "UNAVAILABLE", "Try later", None
    )
    await session.websockets_api.emit("ASSET_CREATED", {"resource_id": "other"})

    second = HomeInterpreter(client_session=session, repl_state=ReplState())
    await second._enter()
    assert await _completions_for(second, "asset info ") == {"existing"}
    await second._exit()


async def test_switching_interpreters_reuses_cached_completions_without_resubscribing(
    session, monkeypatch
):
    monkeypatch.setattr(agents_module, "display_all_agents", Mock())
    session.rest_api.get_all_assets.return_value = [{"resource_id": "asset-1"}]
    session.rest_api.get_all_agents.return_value = [{"agent_id": "agent-1"}]
    await session.connect()

    session.websockets_api.subscribe_calls.clear()
    session.websockets_api.unsubscribe_calls.clear()

    agents_first = _build_interpreter(AgentsInterpreter, session)
    await agents_first._enter()
    assert await _completions_for(agents_first, "interact ") == {"agent-1"}
    assert await _completions_for(agents_first, "asset info ") == {"asset-1"}
    await agents_first._exit()

    # Reset after warming agents and assets via completion requests.
    for method in (
        "get_all_assets",
        "get_all_artifacts",
        "get_all_payloads",
        "get_all_agents",
        "get_all_agent_tasks",
    ):
        getattr(session.rest_api, method).reset_mock()

    interact = _build_interpreter(InteractAgentInterpreter, session)
    await interact._enter()
    assert await _completions_for(interact, "info ") == {"agent-1"}
    assert await _completions_for(interact, "asset info ") == {"asset-1"}
    await interact._exit()

    agents_second = _build_interpreter(AgentsInterpreter, session)
    await agents_second._enter()
    assert await _completions_for(agents_second, "interact ") == {"agent-1"}
    await agents_second._exit()

    assert session.websockets_api.subscribe_calls == [
        ("AGENT_REGISTERED",),
        ("AGENT_TASK_COMPLETED",),
        ("AGENT_REGISTERED",),
    ]
    assert session.websockets_api.unsubscribe_calls == [
        ("AGENT_REGISTERED",),
        ("AGENT_TASK_COMPLETED",),
        ("AGENT_REGISTERED",),
    ]
    # Only AgentsInterpreter.on_enter fetched agents for display; completions hit cache.
    assert session.rest_api.get_all_agents.await_count == 1
    for method in (
        "get_all_assets",
        "get_all_artifacts",
        "get_all_payloads",
        "get_all_agent_tasks",
        "get_all_listeners",
        "get_all_listener_templates",
        "get_all_agent_generators",
        "get_all_agent_templates",
    ):
        getattr(session.rest_api, method).assert_not_awaited()


async def test_command_registered_after_enter_resolves_live_completion_data(session):
    class DynamicAgentCommand(BaseConnectedCommand):
        name = "inspect_agent"
        autocompletes = Autocomplete.AGENT_ID

        def configure_parser(self, parser: ArgumentParser) -> None:
            parser.add_argument("agent_id")

        async def run(self, context: ConnectedContext):
            return ContinueSignal()

    session.rest_api.get_all_agents.return_value = [{"agent_id": "agent-1"}]
    await session.connect()

    interpreter = HomeInterpreter(client_session=session, repl_state=ReplState())
    await interpreter._enter()
    interpreter.register_command(DynamicAgentCommand)
    session.rest_api.get_all_agents.assert_not_awaited()

    assert await _completions_for(interpreter, "inspect_agent ") == {"agent-1"}
    session.rest_api.get_all_agents.assert_awaited_once()

    session.rest_api.get_all_agents.return_value = [
        {"agent_id": "agent-1"},
        {"agent_id": "agent-2"},
    ]
    await session.websockets_api.emit("AGENT_REGISTERED", {"agent_id": "agent-2"})
    assert await _completions_for(interpreter, "inspect_agent ") == {
        "agent-1",
        "agent-2",
    }

    await interpreter._exit()


async def test_session_and_template_option_completions_resolve_dynamically(
    session, monkeypatch
):
    sessions = [SimpleNamespace(client_session_id="sess-1")]
    monkeypatch.setattr(
        base_interpreter_module,
        "_client_sessions_service",
        SimpleNamespace(get_all_client_sessions=lambda: list(sessions)),
    )
    await session.connect()

    use_listener = _build_interpreter(UseListenerTemplateInterpreter, session)
    await use_listener._enter()
    assert await _completions_for(use_listener, "set ") == {"port"}
    assert await _completions_for(use_listener, "session info ") == {"sess-1"}

    sessions.append(SimpleNamespace(client_session_id="sess-2"))
    assert await _completions_for(use_listener, "session info ") == {"sess-1", "sess-2"}
    await use_listener._exit()

    use_agent = _build_interpreter(UseAgentTemplateInterpreter, session)
    await use_agent._enter()
    assert await _completions_for(use_agent, "set ") == {"sleep"}
    await use_agent._exit()


async def test_interact_agent_interpreter_resolves_capabilities_and_store_on_demand(
    session,
):
    session.rest_api.get_all_assets.return_value = [{"resource_id": "asset-1"}]
    await session.connect()

    interpreter = InteractAgentInterpreter(
        client_session=session,
        repl_state=ReplState(),
        agent={
            "name": "agent",
            "agent_id": "agent",
            "agent_type": {
                "agent_capabilities": {
                    "whoami": {
                        "name": "whoami",
                        "description": "Print current user",
                        "options": {},
                    }
                }
            },
        },
    )
    await interpreter._enter()
    session.rest_api.get_all_assets.assert_not_awaited()

    assert "whoami" in await _completions_for(interpreter, "")
    session.rest_api.get_all_assets.assert_not_awaited()

    assert await _completions_for(interpreter, "asset info ") == {"asset-1"}
    session.rest_api.get_all_assets.assert_awaited_once()

    await interpreter._exit()


async def test_home_interpreter_completes_user_and_user_account_ids_on_demand(session):
    session.rest_api.get_all_users_info.return_value = [{"user_id": "user-1"}]
    session.rest_api.get_all_user_accounts.return_value = [{"user_account_id": "ua-1"}]
    await session.connect()

    interpreter = HomeInterpreter(client_session=session, repl_state=ReplState())
    await interpreter._enter()
    session.rest_api.get_all_users_info.assert_not_awaited()
    session.rest_api.get_all_user_accounts.assert_not_awaited()

    assert await _completions_for(interpreter, "user info ") == {"user-1"}
    assert await _completions_for(interpreter, "user_account update ") == {"ua-1"}
    assert await _completions_for(interpreter, "server ") == {"config", "release"}

    await interpreter._exit()


@pytest.mark.parametrize("shows_listing", [True, False])
async def test_generator_entry_displays_lists_only_in_generator_context(
    session, monkeypatch, capsys, shows_listing
):
    import consortium.client.repl_interface.base_interpreter as base_module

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
    session.rest_api.get_all_agent_generators.return_value = generators
    session.rest_api.get_all_agent_templates.return_value = templates
    monkeypatch.setattr(base_module, "print_error", Mock())
    await session.connect()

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
        await interpreter._enter()
        output = capsys.readouterr().out
        if shows_listing:
            assert "Agent Generators" in output
            assert "GenOne" in output
            assert "Agent Templates" in output
            assert "TplOne" in output
        else:
            assert output == ""

        assert await session.completion_store.get(Autocomplete.AGENT_GENERATOR_ID) == [
            "gen-1"
        ]
        assert await session.completion_store.get(Autocomplete.AGENT_TEMPLATE_ID) == [
            "tpl-1"
        ]
        session.rest_api.get_all_agents.assert_not_awaited()
        session.rest_api.get_all_listeners.assert_not_awaited()
        base_module.print_error.assert_not_called()
    finally:
        await interpreter._exit()
