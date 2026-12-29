import asyncio

import pytest

from consortium.api.models.agent_generator_models import AgentGeneratorModel
from consortium.api.models.agent_models import AgentModel
from consortium.api.models.agent_template_models import AgentTemplateModel
from consortium.api.models.listener_models import ListenerModel
from consortium.api.models.listener_template_models import ListenerTemplateModel
from consortium.api.models.remote_provider_models import RemoteProviderModel
from consortium.api.models.repository_models import (
    ArtifactModel,
    AssetModel,
    PayloadModel,
)
from consortium.api.models.role_models import RoleModel
from consortium.api.models.stage_models import StageModel
from consortium.api.models.user_account_models import UserAccountModel
from consortium.api.models.user_models import UserModel
from consortium.client.interpreters.agents_interpreter import AgentsInterpreter
from consortium.client.interpreters.generators_interpreter import GeneratorsInterpreter
from consortium.client.interpreters.home_interpreter import HomeInterpreter
from consortium.client.interpreters.listeners_interpreter import ListenersInterpreter
from consortium.client.models.repl_state_model import ReplState
from tests.client_tests.conftest import connect_session, typed_input
from tests.client_tests.wire_payloads import wire_payload

pytestmark = pytest.mark.anyio

_ID = "0785ee10-1111-4111-8111-111111111111"


async def _shown(session, terminal, interpreter_type, command: str) -> str:
    interpreter = interpreter_type(client_session=session, repl_state=ReplState())
    with typed_input(command, "exit"):
        await asyncio.wait_for(interpreter.run(), 10)
    return terminal.export_text()


@pytest.mark.parametrize(
    ("interpreter_type", "command", "path", "model", "fields"),
    [
        (
            AgentsInterpreter,
            "list",
            "/agents",
            AgentModel,
            {"agent_id": _ID, "datetime_last_checked_in": "2026-01-01T00:00:00+00:00"},
        ),
        (
            ListenersInterpreter,
            "list",
            "/listeners",
            ListenerModel,
            {"listener_id": _ID},
        ),
        (
            ListenersInterpreter,
            "template list",
            "/listener-templates",
            ListenerTemplateModel,
            {"listener_template_id": _ID},
        ),
        (
            GeneratorsInterpreter,
            "list",
            "/agent-generators",
            AgentGeneratorModel,
            {"agent_generator_id": _ID},
        ),
        (
            GeneratorsInterpreter,
            "template list",
            "/agent-templates",
            AgentTemplateModel,
            {"agent_template_id": _ID},
        ),
        (
            HomeInterpreter,
            "asset list",
            "/assets",
            AssetModel,
            {"resource_id": _ID},
        ),
        (
            HomeInterpreter,
            "artifact list",
            "/artifacts",
            ArtifactModel,
            {"resource_id": _ID},
        ),
        (
            HomeInterpreter,
            "payload list",
            "/payloads",
            PayloadModel,
            {"resource_id": _ID},
        ),
        (
            HomeInterpreter,
            "stage list",
            "/stages",
            StageModel,
            {"stage_id": _ID},
        ),
        (HomeInterpreter, "role list", "/roles", RoleModel, {"role_id": _ID}),
        (HomeInterpreter, "user list", "/users", UserModel, {"user_id": _ID}),
        (
            HomeInterpreter,
            "user_account list",
            "/user-accounts",
            UserAccountModel,
            {"user_account_id": _ID},
        ),
        (
            HomeInterpreter,
            "remote_provider list",
            "/remote-providers",
            RemoteProviderModel,
            {"provider_id": _ID},
        ),
    ],
)
async def test_lists_show_short_ids_and_whole_ones_on_request(
    client_sessions,
    fake_server,
    terminal,
    interpreter_type,
    command,
    path,
    model,
    fields,
):
    # Narrow enough that a whole ID only fits if the other columns give way.
    terminal.width = 80
    session = await connect_session(client_sessions)
    fake_server.respond("GET", path, body=[wire_payload(model, **fields)])

    short = await _shown(session, terminal, interpreter_type, command)
    assert _ID[:8] in short and _ID[:9] not in short

    assert _ID in await _shown(session, terminal, interpreter_type, f"{command} -f")


async def test_session_list_shows_short_ids_and_whole_ones_on_request(
    client_sessions, fake_server, terminal
):
    terminal.width = 80
    session = await connect_session(client_sessions)
    whole_id = str(session.client_session_id)

    short = await _shown(session, terminal, HomeInterpreter, "session list")
    assert whole_id[:8] in short and whole_id not in short

    assert whole_id in await _shown(
        session, terminal, HomeInterpreter, "session list --full-id"
    )
