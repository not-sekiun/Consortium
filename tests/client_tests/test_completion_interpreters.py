import asyncio
from argparse import ArgumentParser

import pytest
from prompt_toolkit.completion import CompleteEvent
from prompt_toolkit.document import Document

from consortium.api.models.agent_generator_models import AgentGeneratorModel
from consortium.api.models.agent_models import AgentModel
from consortium.api.models.agent_template_models import AgentTemplateModel
from consortium.api.models.listener_template_models import ListenerTemplateModel
from consortium.api.models.repository_models import AssetModel
from consortium.api.models.user_account_models import UserAccountModel
from consortium.api.models.user_models import UserModel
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
from consortium.client.models.interpreter_signal_models import (
    ContinueSignal,
    ExitClientSignal,
)
from consortium.client.models.repl_state_model import ReplState
from consortium.client.repl_interface.autocompletes import Autocomplete
from consortium.client.repl_interface.base_command import BaseConnectedCommand
from tests.client_tests.conftest import connect_session, eventually, running
from tests.client_tests.wire_payloads import wire_model, wire_payload

pytestmark = pytest.mark.anyio

# Tab completion inside running interpreters, against the in-memory server. The
# server's request log shows what each completion fetched, and server-pushed events
# show how completions follow changes.

_ASSET_ID = "0b6c2b1e-1d1a-4c55-9b8e-6c0f3d0a7a11"
_OTHER_ASSET_ID = "5e3f6a2d-8c4b-4f1e-a2d9-7b1c0e9f3a22"
_AGENT_TEMPLATE_ID = "9a8b7c6d-5e4f-4a3b-8c2d-1e0f9a8b7c33"
_USER_ID = "3c2b1a09-8f7e-4d6c-9b5a-4e3d2c1b0a44"
_USER_ACCOUNT_ID = "7d6c5b4a-3f2e-4d1c-8b0a-9f8e7d6c5b55"


def _assets(*resource_ids):
    return [wire_payload(AssetModel, resource_id=id_) for id_ in resource_ids]


def _agents(*agent_ids):
    return [wire_payload(AgentModel, agent_id=agent_id) for agent_id in agent_ids]


_AGENT = {
    "agent_id": "agent-1",
    "agent_type": {"name": "TypeOne", "agent_capabilities": {}},
    "name": "agent",
    "endpoint": "10.0.0.1",
    "datetime_last_checked_in": "2026-11-25T00:00:00+00:00",
    "status": "ACTIVE",
}
_AGENT_TEMPLATE = {
    "name": "template",
    "agent_template_id": _AGENT_TEMPLATE_ID,
    "agent_type": {"name": "TypeOne"},
    "options": {"sleep": {"default_value": 5}},
}
_AGENT_TEMPLATE_PAYLOAD = wire_payload(AgentTemplateModel, **_AGENT_TEMPLATE)
_LISTENER_TEMPLATE = ListenerTemplateModel.model_validate(
    wire_payload(
        ListenerTemplateModel,
        name="template",
        listener_template_id="e5f6a7b8-c9d0-4e1f-8a2b-3c4d5e6f7a81",
        options={"port": {"default_value": 8080}},
    )
)


@pytest.fixture
async def session(client_sessions):
    return await connect_session(client_sessions)


def _build_interpreter(interpreter_type, session, agent=_AGENT):
    extra = {}
    if interpreter_type is InteractAgentInterpreter:
        extra["agent"] = wire_model(AgentModel, **agent)
    elif interpreter_type is UseAgentTemplateInterpreter:
        extra["agent_template"] = AgentTemplateModel.model_validate(
            _AGENT_TEMPLATE_PAYLOAD
        )
    elif interpreter_type is UseListenerTemplateInterpreter:
        extra["listener_template"] = _LISTENER_TEMPLATE
    return interpreter_type(client_session=session, repl_state=ReplState(), **extra)


async def _completions_for(interpreter, text: str) -> set[str]:
    return {
        completion.text
        async for completion in interpreter.completer.get_completions_async(
            Document(text), CompleteEvent()
        )
    }


def _fetches(fake_server, path: str) -> int:
    return fake_server.calls("GET", path)


@pytest.mark.parametrize(
    ("interpreter_type", "failing_path", "prompt_prefix"),
    [
        (HomeInterpreter, "/assets/all", "asset info "),
        (AgentsInterpreter, "/tasks/all", "task info "),
        (InteractAgentInterpreter, "/agents/all", "info "),
        (ListenersInterpreter, "/artifacts/all", "artifact info "),
        (GeneratorsInterpreter, "/payloads/all", "payload info "),
        (UseAgentTemplateInterpreter, "/agent-templates/all", "use "),
        (UseListenerTemplateInterpreter, "/listener-templates/all", "use "),
    ],
)
async def test_completion_fetch_failures_do_not_block_entry_or_crash_completion(
    session, fake_server, capsys, interpreter_type, failing_path, prompt_prefix
):
    fake_server.fail("GET", failing_path, 503, "UNAVAILABLE", "Try later")
    subscribed_before = fake_server.sockets_of("operator")[0].subscribed_events()
    interpreter = _build_interpreter(interpreter_type, session)

    async with running(interpreter) as outcome:
        # No completion fetch runs until the user asks for completions.
        assert _fetches(fake_server, failing_path) == 0
        assert "Try later" not in capsys.readouterr().out

        assert await _completions_for(interpreter, prompt_prefix) == set()
        assert "Try later" in capsys.readouterr().out

    assert isinstance(outcome.signal, ExitClientSignal)
    # Leaving removed every subscription the interpreter added.
    assert (
        fake_server.sockets_of("operator")[0].subscribed_events() == subscribed_before
    )


async def test_slow_on_demand_completion_is_cancelled_by_disconnect_not_by_leaving(
    client_sessions, session, fake_server
):
    fetching, cancelled = asyncio.Event(), asyncio.Event()

    async def slow_assets():
        fetching.set()
        try:
            await asyncio.Future()
        finally:
            cancelled.set()

    fake_server.respond("GET", "/assets/all", 200, slow_assets)
    interpreter = HomeInterpreter(client_session=session, repl_state=ReplState())

    async with running(interpreter):
        completion = asyncio.create_task(_completions_for(interpreter, "asset info "))
        await asyncio.wait_for(fetching.wait(), 5)

    # Leaving an interpreter keeps the session's shared fetch alive.
    assert not cancelled.is_set()

    await asyncio.wait_for(
        client_sessions.remove_client_session_by_client_session_id(
            session.client_session_id
        ),
        5,
    )
    assert cancelled.is_set()
    await asyncio.gather(completion, return_exceptions=True)


async def test_agent_completions_follow_registration_deregistration_and_deletion(
    session, fake_server
):
    socket = fake_server.sockets_of("operator")[0]
    interpreter = _build_interpreter(InteractAgentInterpreter, session)

    async with running(interpreter):
        for event_type, agents in [
            ("AGENT_REGISTERED", ["other"]),
            ("AGENT_DEREGISTERED", []),
            ("AGENT_REGISTERED", ["returned"]),
            ("AGENT_DELETED", []),
        ]:
            fake_server.respond("GET", "/agents/all", body=_agents(*agents))
            socket.push_event(event_type, {"agent_id": "changed"})
            expected = set(agents)

            async def caught_up(expected=expected):
                return await _completions_for(interpreter, "info ") == expected

            await eventually(caught_up)


@pytest.mark.parametrize(
    ("interpreter_type", "listed_paths"),
    [
        (AgentsInterpreter, ("/agents/all",)),
        (ListenersInterpreter, ("/listeners/all", "/listener-templates/all")),
        (GeneratorsInterpreter, ("/agent-generators/all", "/agent-templates/all")),
    ],
)
async def test_initial_lists_are_fetched_fresh_on_every_entry(
    session, fake_server, capsys, interpreter_type, listed_paths
):
    for _ in range(2):
        async with running(_build_interpreter(interpreter_type, session)):
            pass

    for path in listed_paths:
        assert _fetches(fake_server, path) == 2
    assert "Error" not in capsys.readouterr().out


async def test_completions_survive_navigation_and_a_failed_reload(session, fake_server):
    fake_server.respond("GET", "/assets/all", body=_assets(_OTHER_ASSET_ID))

    first = HomeInterpreter(client_session=session, repl_state=ReplState())
    async with running(first):
        assert await _completions_for(first, "asset info ") == {_OTHER_ASSET_ID}

    fake_server.fail("GET", "/assets/all", 503, "UNAVAILABLE", "Try later")
    fake_server.sockets_of("operator")[0].push_event("ASSET_CREATED")

    second = HomeInterpreter(client_session=session, repl_state=ReplState())
    async with running(second):

        async def reload_attempted():
            completions = await _completions_for(second, "asset info ")
            return completions if _fetches(fake_server, "/assets/all") == 2 else None

        # The failed reload keeps the last good snapshot.
        assert await eventually(reload_attempted) == {_OTHER_ASSET_ID}


async def test_switching_interpreters_reuses_cached_completions(session, fake_server):
    fake_server.respond("GET", "/assets/all", body=_assets(_ASSET_ID))
    fake_server.respond("GET", "/agents/all", body=[wire_payload(AgentModel, **_AGENT)])
    socket = fake_server.sockets_of("operator")[0]
    subscribed_before = socket.subscribed_events()

    agents_first = _build_interpreter(AgentsInterpreter, session)
    async with running(agents_first):
        assert await _completions_for(agents_first, "interact ") == {"agent-1"}
        assert await _completions_for(agents_first, "asset info ") == {_ASSET_ID}

    interact = _build_interpreter(InteractAgentInterpreter, session)
    async with running(interact):
        assert await _completions_for(interact, "info ") == {"agent-1"}
        assert await _completions_for(interact, "asset info ") == {_ASSET_ID}

    agents_second = _build_interpreter(AgentsInterpreter, session)
    async with running(agents_second):
        assert await _completions_for(agents_second, "interact ") == {"agent-1"}

    # Each AgentsInterpreter entry lists agents; completions fetched them only once.
    assert _fetches(fake_server, "/agents/all") == 3
    assert _fetches(fake_server, "/assets/all") == 1
    for path in (
        "/artifacts/all",
        "/payloads/all",
        "/tasks/all",
        "/listeners/all",
        "/listener-templates/all",
        "/agent-generators/all",
        "/agent-templates/all",
    ):
        assert _fetches(fake_server, path) == 0
    assert socket.subscribed_events() == subscribed_before


async def test_command_registered_while_running_resolves_live_completion_data(
    session, fake_server
):
    class InspectAgentCommand(BaseConnectedCommand):
        name = "inspect_agent"
        autocompletes = Autocomplete.AGENT_ID

        def configure_parser(self, parser: ArgumentParser) -> None:
            parser.add_argument("agent_id")

        async def run(self, context: ConnectedContext):
            return ContinueSignal()

    fake_server.respond("GET", "/agents/all", body=_agents("agent-1"))
    interpreter = HomeInterpreter(client_session=session, repl_state=ReplState())

    async with running(interpreter):
        interpreter.register_command(InspectAgentCommand)
        assert _fetches(fake_server, "/agents/all") == 0

        assert await _completions_for(interpreter, "inspect_agent ") == {"agent-1"}
        assert _fetches(fake_server, "/agents/all") == 1

        fake_server.respond(
            "GET",
            "/agents/all",
            body=_agents("agent-1", "agent-2"),
        )
        fake_server.sockets_of("operator")[0].push_event("AGENT_REGISTERED")

        async def caught_up():
            completions = await _completions_for(interpreter, "inspect_agent ")
            return completions == {"agent-1", "agent-2"}

        await eventually(caught_up)


async def test_session_and_template_option_completions_resolve_dynamically(
    client_sessions, session
):
    use_listener = _build_interpreter(UseListenerTemplateInterpreter, session)
    async with running(use_listener):
        assert await _completions_for(use_listener, "set ") == {"port"}
        assert await _completions_for(use_listener, "session info ") == {
            str(session.client_session_id)
        }

        other = await connect_session(client_sessions, "other")
        assert await _completions_for(use_listener, "session info ") == {
            str(session.client_session_id),
            str(other.client_session_id),
        }

    use_agent = _build_interpreter(UseAgentTemplateInterpreter, session)
    async with running(use_agent):
        assert await _completions_for(use_agent, "set ") == {"sleep"}


async def test_interact_agent_interpreter_resolves_capabilities_and_store_on_demand(
    session, fake_server
):
    fake_server.respond("GET", "/assets/all", body=_assets(_ASSET_ID))
    agent = _AGENT | {
        "agent_type": {
            "name": "TypeOne",
            "agent_capabilities": {
                "whoami": {
                    "name": "whoami",
                    "description": "Print current user",
                    "options": {},
                }
            },
        }
    }
    interpreter = _build_interpreter(InteractAgentInterpreter, session, agent=agent)

    async with running(interpreter):
        assert "whoami" in await _completions_for(interpreter, "")
        assert _fetches(fake_server, "/assets/all") == 0

        assert await _completions_for(interpreter, "asset info ") == {_ASSET_ID}
        assert _fetches(fake_server, "/assets/all") == 1


async def test_home_interpreter_completes_user_and_user_account_ids_on_demand(
    session, fake_server
):
    fake_server.respond(
        "GET", "/users/all", body=[wire_payload(UserModel, user_id=_USER_ID)]
    )
    fake_server.respond(
        "GET",
        "/user-accounts/all",
        body=[wire_payload(UserAccountModel, user_account_id=_USER_ACCOUNT_ID)],
    )
    interpreter = HomeInterpreter(client_session=session, repl_state=ReplState())

    async with running(interpreter):
        assert _fetches(fake_server, "/users/all") == 0
        assert _fetches(fake_server, "/user-accounts/all") == 0

        assert await _completions_for(interpreter, "user info ") == {_USER_ID}
        assert await _completions_for(interpreter, "user_account update ") == {
            _USER_ACCOUNT_ID
        }
        assert await _completions_for(interpreter, "server ") == {"config", "release"}


@pytest.mark.parametrize("shows_listing", [True, False])
async def test_generator_listings_are_shown_only_in_the_generators_interpreter(
    session, fake_server, capsys, shows_listing
):
    fake_server.respond(
        "GET",
        "/agent-generators/all",
        body=[
            wire_payload(
                AgentGeneratorModel,
                agent_generator_id="gen-1",
                agent_type={"name": "TypeOne"},
                name="GenOne",
                agent_generator_build_steps=[],
                status={"state": "COMPLETED"},
                parameters={"retry_count": 3},
            )
        ],
    )
    fake_server.respond(
        "GET",
        "/agent-templates/all",
        body=[_AGENT_TEMPLATE_PAYLOAD],
    )
    interpreter = _build_interpreter(
        GeneratorsInterpreter if shows_listing else UseAgentTemplateInterpreter,
        session,
    )
    capsys.readouterr()

    async with running(interpreter):
        output = capsys.readouterr().out
        for listed in ("Agent Generators", "GenOne", "Agent Templates", "template"):
            assert (listed in output) is shows_listing
        assert await session.completion_store.get(Autocomplete.AGENT_GENERATOR_ID) == [
            "gen-1"
        ]
        assert await session.completion_store.get(Autocomplete.AGENT_TEMPLATE_ID) == [
            _AGENT_TEMPLATE_ID
        ]

    assert _fetches(fake_server, "/agents/all") == 0
    assert _fetches(fake_server, "/listeners/all") == 0
