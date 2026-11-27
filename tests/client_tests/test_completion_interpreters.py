import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

import consortium.client.repl_interface.base_interpreter as base_module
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
from consortium.client.models.interpreter_context_models import (
    BaseInterpreterContext,
    InteractAgentInterpreterContext,
    UseAgentTemplateInterpreterContext,
    UseListenerTemplateInterpreterContext,
)
from consortium.client.repl_interface.autocompletes import Autocomplete
from consortium.client.repl_interface.completion_store import (
    CompletionCollection,
    CompletionStore,
)

pytestmark = pytest.mark.anyio


@pytest.fixture(scope="session")
def anyio_backend():
    return "asyncio"


class _Events:
    connected = True
    running = True

    def __init__(self):
        self.handlers = {}

    async def subscribe_to_events(self, event_handlers):
        for event_type, handler in event_handlers.items():
            self.handlers.setdefault(event_type, []).append(handler)

    async def unsubscribe_from_events(self, event_handlers):
        for event_type, handler in event_handlers.items():
            self.handlers[event_type].remove(handler)
            if not self.handlers[event_type]:
                del self.handlers[event_type]

    async def emit(self, event_type, data):
        for handler in tuple(self.handlers.get(event_type, [])):
            await handler({"type": event_type, "data": data})


@pytest.fixture
def session(monkeypatch):
    monkeypatch.setattr(base_module, "print_error", Mock())
    rest_api = SimpleNamespace(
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
        }
    )
    websockets_api = _Events()
    return SimpleNamespace(
        rest_api=rest_api,
        websockets_api=websockets_api,
        completion_store=CompletionStore(rest_api, websockets_api),
    )


def _context(interpreter_type):
    if interpreter_type is InteractAgentInterpreter:
        return InteractAgentInterpreterContext(
            agent={
                "name": "agent",
                "agent_id": "agent",
                "agent_type": {"agent_capabilities": {}},
            }
        )
    if interpreter_type is UseAgentTemplateInterpreter:
        return UseAgentTemplateInterpreterContext(
            agent_template={
                "name": "template",
                "agent_template_id": "template",
                "options": {},
            }
        )
    if interpreter_type is UseListenerTemplateInterpreter:
        return UseListenerTemplateInterpreterContext(
            listener_template={
                "name": "template",
                "listener_template_id": "template",
                "options": {},
            }
        )
    return BaseInterpreterContext()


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
    interpreter = interpreter_type(
        client_session=session, interpreter_context=_context(interpreter_type)
    )

    await asyncio.wait_for(interpreter._enter(), timeout=1)
    await interpreter.client_session.completion_store.wait_idle()
    await interpreter._loop()

    assert base_module.print_error.called
    assert all(
        call.kwargs["exc"] is error for call in base_module.print_error.call_args_list
    )
    await interpreter._exit()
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
    interpreter = HomeInterpreter(
        client_session=session, interpreter_context=BaseInterpreterContext()
    )

    await asyncio.wait_for(interpreter._enter(), timeout=1)
    await fetching.wait()
    await interpreter._loop()
    await interpreter._exit()

    assert cancelled.is_set()
    assert session.websockets_api.handlers == {}


async def test_interaction_agent_ids_follow_registration_and_deletion(session):
    interpreter = InteractAgentInterpreter(
        client_session=session, interpreter_context=_context(InteractAgentInterpreter)
    )
    await interpreter._enter()
    await interpreter.client_session.completion_store.wait_idle()
    assert {
        "AGENT_REGISTERED",
        "AGENT_DELETED",
    } <= session.websockets_api.handlers.keys()

    session.rest_api.get_all_agents.return_value = [{"agent_id": "other"}]
    await session.websockets_api.emit("AGENT_REGISTERED", {"agent_id": "other"})
    await interpreter.client_session.completion_store.wait_idle()
    assert interpreter.get_autocomplete_resolutions()[Autocomplete.AGENT_ID] == [
        "other"
    ]

    session.rest_api.get_all_agents.return_value = []
    await session.websockets_api.emit("AGENT_DELETED", {"agent_id": "other"})
    await interpreter.client_session.completion_store.wait_idle()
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
    first = interpreter_type(
        client_session=session, interpreter_context=_context(interpreter_type)
    )
    await first._enter()
    await first.client_session.completion_store.wait_idle()
    await first._exit()

    for method in fetch_methods:
        getattr(session.rest_api, method).reset_mock()

    second = interpreter_type(
        client_session=session, interpreter_context=_context(interpreter_type)
    )
    await second._enter()

    for method in fetch_methods:
        assert getattr(session.rest_api, method).await_count >= 1
    base_module.print_error.assert_not_called()
    await second.client_session.completion_store.wait_idle()
    await second._exit()


async def test_session_snapshots_survive_navigation_and_failed_reload(session):
    session.rest_api.get_all_assets.return_value = [{"resource_id": "existing"}]
    first = HomeInterpreter(
        client_session=session, interpreter_context=BaseInterpreterContext()
    )
    await first._enter()
    await first.client_session.completion_store.wait_idle()
    await first._exit()
    session.rest_api.get_all_assets.side_effect = RestAPIOperationError(
        503, "UNAVAILABLE", "Try later", None
    )
    second = HomeInterpreter(
        client_session=session, interpreter_context=BaseInterpreterContext()
    )

    await second._enter()
    await second.client_session.completion_store.wait_idle()

    assert second.get_autocomplete_resolutions()[Autocomplete.ASSET_ID] == ["existing"]
    await second._exit()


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
def test_interpreters_infer_completion_collections_from_commands(
    session, interpreter_type, expected
):
    interpreter = interpreter_type(
        client_session=session, interpreter_context=_context(interpreter_type)
    )

    assert set(interpreter.completion_collections) == expected
