import asyncio
from argparse import ArgumentParser
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from prompt_toolkit.completion import CompleteEvent
from prompt_toolkit.document import Document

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
from consortium.client.repl_interface.completion_store import (
    CompletionCollection,
)

pytestmark = pytest.mark.anyio


@pytest.fixture(scope="session")
def anyio_backend():
    return "asyncio"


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
    rest_api = SimpleNamespace(
        json_web_token="token",
        connect=AsyncMock(),
        close=AsyncMock(),
        disconnect=AsyncMock(),
        **{
            method: AsyncMock(return_value=[])
            for method in (
                "get_all_assets",
                "get_all_artifacts",
                "get_all_payloads",
                "get_all_agents",
                "get_all_agent_tasks",
                "get_all_listeners",
                "get_all_listener_templates",
                "get_all_agent_generators",
                "get_all_agent_templates",
            )
        },
    )
    websockets_api = _Events()
    monkeypatch.setattr(session_module, "RestAPI", Mock(return_value=rest_api))
    monkeypatch.setattr(
        session_module, "WebsocketsEventsAPI", Mock(return_value=websockets_api)
    )
    client_session = ClientSession("user", "password", "localhost", 9999)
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
                "options": {},
            },
        )
    if interpreter_type is UseListenerTemplateInterpreter:
        return UseListenerTemplateInterpreter(
            client_session=session,
            repl_state=ReplState(),
            listener_template={
                "name": "template",
                "listener_template_id": "template",
                "options": {},
            },
        )
    return interpreter_type(client_session=session, repl_state=ReplState())


@pytest.mark.parametrize(
    ("interpreter_type", "failing_methods"),
    [
        (HomeInterpreter, ("get_all_assets", "get_all_artifacts", "get_all_payloads")),
        (AgentsInterpreter, ("get_all_assets", "get_all_agent_tasks")),
        (
            InteractAgentInterpreter,
            ("get_all_assets", "get_all_agents", "get_all_agent_tasks"),
        ),
        (ListenersInterpreter, ("get_all_assets", "get_all_artifacts")),
        (GeneratorsInterpreter, ("get_all_assets", "get_all_payloads")),
        (
            UseAgentTemplateInterpreter,
            ("get_all_assets", "get_all_agent_generators", "get_all_agent_templates"),
        ),
        (
            UseListenerTemplateInterpreter,
            ("get_all_assets", "get_all_listeners", "get_all_listener_templates"),
        ),
    ],
)
async def test_completion_fetch_failures_do_not_block_interpreter_entry(
    session, interpreter_type, failing_methods
):
    error = RestAPIOperationError(503, "UNAVAILABLE", "Try later", None)
    for method in failing_methods:
        getattr(session.rest_api, method).side_effect = error
    await asyncio.wait_for(session.connect(), timeout=1)
    interpreter = _build_interpreter(interpreter_type, session)

    await asyncio.wait_for(interpreter._enter(), timeout=1)
    await session.completion_store.wait_idle()
    await interpreter._loop()

    assert session_module.print_error.called
    assert all(
        call.kwargs["exc"] is error
        for call in session_module.print_error.call_args_list
    )
    await interpreter._exit()
    assert session.completion_store.is_active
    await session.disconnect()
    assert not session.completion_store.is_active
    assert session.websockets_api.handlers == {}


async def test_slow_optional_loading_leaves_interpreter_usable_and_cleans_up(session):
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
    await fetching.wait()
    await interpreter._loop()
    await interpreter._exit()

    # Leaving an interpreter keeps session completion loading alive until disconnect.
    assert not cancelled.is_set()
    assert session.completion_store.is_active

    await session.disconnect()
    assert cancelled.is_set()
    assert not session.completion_store.is_active
    assert session.websockets_api.handlers == {}


async def test_interaction_agent_ids_follow_registration_and_deletion(session):
    await session.connect()
    interpreter = _build_interpreter(InteractAgentInterpreter, session)
    await interpreter._enter()
    await session.completion_store.wait_idle()
    assert {
        "AGENT_REGISTERED",
        "AGENT_DELETED",
    } <= session.websockets_api.handlers.keys()

    session.rest_api.get_all_agents.return_value = [{"agent_id": "other"}]
    await session.websockets_api.emit("AGENT_REGISTERED", {"agent_id": "other"})
    await session.completion_store.wait_idle()
    assert interpreter.get_autocomplete_resolutions()[Autocomplete.AGENT_ID] == [
        "other"
    ]

    session.rest_api.get_all_agents.return_value = []
    await session.websockets_api.emit("AGENT_DELETED", {"agent_id": "other"})
    await session.completion_store.wait_idle()
    assert interpreter.get_autocomplete_resolutions()[Autocomplete.AGENT_ID] == []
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
    await session.completion_store.wait_idle()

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
    await session.completion_store.wait_idle()

    first = HomeInterpreter(client_session=session, repl_state=ReplState())
    await first._enter()
    await first._exit()

    session.rest_api.get_all_assets.side_effect = RestAPIOperationError(
        503, "UNAVAILABLE", "Try later", None
    )
    await session.websockets_api.emit("ASSET_UPDATED", {"resource_id": "existing"})
    await session.completion_store.wait_idle()

    second = HomeInterpreter(client_session=session, repl_state=ReplState())
    await second._enter()

    assert second.get_autocomplete_resolutions()[Autocomplete.ASSET_ID] == ["existing"]
    await second._exit()


async def test_switching_interpreters_does_not_resubscribe_or_refetch_completions(
    session, monkeypatch
):
    monkeypatch.setattr(agents_module, "display_all_agents", Mock())
    session.rest_api.get_all_assets.return_value = [{"resource_id": "asset-1"}]
    session.rest_api.get_all_agents.return_value = [{"agent_id": "agent-1"}]
    await session.connect()
    await session.completion_store.wait_idle()

    # Clear initial connect calls to verify switches never tear down the store.
    session.websockets_api.subscribe_calls.clear()
    session.websockets_api.unsubscribe_calls.clear()
    for method in (
        "get_all_assets",
        "get_all_artifacts",
        "get_all_payloads",
        "get_all_agents",
        "get_all_agent_tasks",
        "get_all_listeners",
        "get_all_listener_templates",
        "get_all_agent_generators",
        "get_all_agent_templates",
    ):
        getattr(session.rest_api, method).reset_mock()

    agents_first = _build_interpreter(AgentsInterpreter, session)
    await agents_first._enter()
    assert agents_first.get_autocomplete_resolutions()[Autocomplete.AGENT_ID] == [
        "agent-1"
    ]
    await agents_first._exit()

    interact = _build_interpreter(InteractAgentInterpreter, session)
    await interact._enter()
    assert interact.get_autocomplete_resolutions()[Autocomplete.ASSET_ID] == ["asset-1"]
    await interact._exit()

    agents_second = _build_interpreter(AgentsInterpreter, session)
    await agents_second._enter()
    await agents_second._exit()

    assert session.completion_store.is_active
    # Only interpreter-owned event handlers subscribed/unsubscribed.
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
    # Only AgentsInterpreter.on_enter fetched agents for display; no completion refetches.
    assert session.rest_api.get_all_agents.await_count == 2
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


async def test_command_registered_after_enter_gets_live_completion_data(session):
    class DynamicAgentCommand(BaseConnectedCommand):
        name = "inspect_agent"
        autocompletes = Autocomplete.AGENT_ID

        def configure_parser(self, parser: ArgumentParser) -> None:
            parser.add_argument("agent_id")

        async def run(self, context: ConnectedContext):
            return ContinueSignal()

    session.rest_api.get_all_agents.return_value = [{"agent_id": "agent-1"}]
    await session.connect()
    await session.completion_store.wait_idle()

    interpreter = HomeInterpreter(client_session=session, repl_state=ReplState())
    await interpreter._enter()
    assert CompletionCollection.AGENTS not in interpreter.completion_collections

    interpreter.register_command(DynamicAgentCommand)
    assert CompletionCollection.AGENTS in interpreter.completion_collections
    assert _completions_for(interpreter, "inspect_agent ") == {"agent-1"}

    session.rest_api.get_all_agents.return_value = [
        {"agent_id": "agent-1"},
        {"agent_id": "agent-2"},
    ]
    await session.websockets_api.emit("AGENT_REGISTERED", {"agent_id": "agent-2"})
    await session.completion_store.wait_idle()
    assert _completions_for(interpreter, "inspect_agent ") == {"agent-1", "agent-2"}

    await interpreter._exit()


async def test_unrelated_collection_updates_do_not_refresh_interpreter_autocomplete(
    session,
):
    await session.connect()
    await session.completion_store.wait_idle()

    interpreter = HomeInterpreter(client_session=session, repl_state=ReplState())
    await interpreter._enter()
    interpreter.refresh_autocomplete = Mock(wraps=interpreter.refresh_autocomplete)

    await session.websockets_api.emit("AGENT_TASKED", {"task_id": "task-1"})
    await session.completion_store.wait_idle()
    interpreter.refresh_autocomplete.assert_not_called()

    await session.websockets_api.emit("ASSET_CREATED", {"resource_id": "asset-1"})
    await session.completion_store.wait_idle()
    interpreter.refresh_autocomplete.assert_called_once()

    await interpreter._exit()
    interpreter.refresh_autocomplete.reset_mock()
    await session.websockets_api.emit("ASSET_DELETED", {"resource_id": "asset-1"})
    await session.completion_store.wait_idle()
    interpreter.refresh_autocomplete.assert_not_called()


def _completions_for(interpreter, text: str) -> set[str]:
    return {
        completion.text
        for completion in interpreter.completer.get_completions(
            Document(text), CompleteEvent()
        )
    }


@pytest.mark.parametrize(
    ("interpreter_type", "expected"),
    [
        (
            HomeInterpreter,
            {
                CompletionCollection.ASSETS,
                CompletionCollection.ARTIFACTS,
                CompletionCollection.PAYLOADS,
            },
        ),
        (
            AgentsInterpreter,
            {
                CompletionCollection.ASSETS,
                CompletionCollection.ARTIFACTS,
                CompletionCollection.PAYLOADS,
                CompletionCollection.AGENTS,
                CompletionCollection.TASKS,
            },
        ),
        (
            InteractAgentInterpreter,
            {
                CompletionCollection.ASSETS,
                CompletionCollection.ARTIFACTS,
                CompletionCollection.PAYLOADS,
                CompletionCollection.AGENTS,
                CompletionCollection.TASKS,
            },
        ),
        (
            ListenersInterpreter,
            {
                CompletionCollection.ASSETS,
                CompletionCollection.ARTIFACTS,
                CompletionCollection.PAYLOADS,
                CompletionCollection.LISTENERS,
                CompletionCollection.LISTENER_TEMPLATES,
            },
        ),
        (
            UseListenerTemplateInterpreter,
            {
                CompletionCollection.ASSETS,
                CompletionCollection.ARTIFACTS,
                CompletionCollection.PAYLOADS,
                CompletionCollection.LISTENERS,
                CompletionCollection.LISTENER_TEMPLATES,
            },
        ),
        (
            GeneratorsInterpreter,
            {
                CompletionCollection.ASSETS,
                CompletionCollection.ARTIFACTS,
                CompletionCollection.PAYLOADS,
                CompletionCollection.AGENT_GENERATORS,
                CompletionCollection.AGENT_TEMPLATES,
            },
        ),
        (
            UseAgentTemplateInterpreter,
            {
                CompletionCollection.ASSETS,
                CompletionCollection.ARTIFACTS,
                CompletionCollection.PAYLOADS,
                CompletionCollection.AGENT_GENERATORS,
                CompletionCollection.AGENT_TEMPLATES,
            },
        ),
    ],
)
async def test_interpreters_infer_completion_collections_from_commands(
    session, interpreter_type, expected
):
    interpreter = _build_interpreter(interpreter_type, session)

    assert set(interpreter.completion_collections) == expected


async def test_enter_and_loop_skip_redundant_autocomplete_rebuilds_until_sessions_change(
    session, monkeypatch
):
    sessions = [SimpleNamespace(client_session_id="sess-1")]
    monkeypatch.setattr(
        base_interpreter_module,
        "_client_sessions_service",
        SimpleNamespace(get_all_client_sessions=lambda: list(sessions)),
    )
    await session.connect()
    await session.completion_store.wait_idle()

    interpreter = HomeInterpreter(client_session=session, repl_state=ReplState())
    interpreter.refresh_autocomplete = Mock(wraps=interpreter.refresh_autocomplete)

    await interpreter._enter()
    interpreter.refresh_autocomplete.assert_called_once()
    assert _completions_for(interpreter, "session info ") == {"sess-1"}

    interpreter.refresh_autocomplete.reset_mock()
    await interpreter._loop()
    await interpreter._loop()
    interpreter.refresh_autocomplete.assert_not_called()

    sessions.append(SimpleNamespace(client_session_id="sess-2"))
    await interpreter._loop()
    interpreter.refresh_autocomplete.assert_called_once()
    assert _completions_for(interpreter, "session info ") == {"sess-1", "sess-2"}

    interpreter.refresh_autocomplete.reset_mock()
    await interpreter._loop()
    interpreter.refresh_autocomplete.assert_not_called()

    await interpreter._exit()


async def test_interact_agent_interpreter_enter_refreshes_once_with_capabilities_and_store(
    session,
):
    session.rest_api.get_all_assets.return_value = [{"resource_id": "asset-1"}]
    await session.connect()
    await session.completion_store.wait_idle()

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
    interpreter.refresh_autocomplete = Mock(wraps=interpreter.refresh_autocomplete)

    await interpreter._enter()

    interpreter.refresh_autocomplete.assert_called_once()
    assert "whoami" in _completions_for(interpreter, "")
    assert _completions_for(interpreter, "asset info ") == {"asset-1"}

    await interpreter._exit()
