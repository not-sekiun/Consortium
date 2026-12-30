import asyncio

import pytest

from consortium.api.models.repository_models import AssetModel
from consortium.api.models.role_models import RoleModel
from consortium.client.interpreters.home_interpreter import HomeInterpreter
from consortium.client.models.repl_state_model import ReplState
from tests.client_tests.conftest import connect_session, typed_input
from tests.client_tests.wire_payloads import wire_payload

pytestmark = pytest.mark.anyio

_ID = "0785ee10-1111-4111-8111-111111111111"
_OTHER_ID = "0785ee10-2222-4222-8222-222222222222"
_LISTENER_ID = "33333333-3333-4333-8333-333333333333"


@pytest.fixture
async def session(client_sessions):
    return await connect_session(client_sessions)


async def _type(session, capsys, command: str) -> str:
    interpreter = HomeInterpreter(client_session=session, repl_state=ReplState())
    with typed_input(command, "exit"):
        await asyncio.wait_for(interpreter.run(), 10)
    return " ".join(capsys.readouterr().out.split())


def _assets(*resource_ids: str) -> list[dict]:
    return [wire_payload(AssetModel, resource_id=each) for each in resource_ids]


async def test_a_whole_id_is_used_without_listing(session, fake_server, capsys):
    await _type(session, capsys, f"asset delete {_ID}")

    assert fake_server.calls("DELETE", f"/assets/{_ID}") == 1
    assert fake_server.calls("GET", "/assets") == 0


async def test_the_start_of_an_id_stands_for_the_whole_one(
    session, fake_server, capsys
):
    fake_server.respond("GET", "/assets", body=_assets(_ID))

    output = await _type(session, capsys, "asset delete 0785")

    assert fake_server.bodies("GET", "/assets")[-1]["params"] == {
        "id_prefix": "0785",
        "limit": 2,
    }
    assert fake_server.calls("DELETE", f"/assets/{_ID}") == 1
    assert _ID in output


@pytest.mark.parametrize(
    ("typed_id", "matching", "list_requests"),
    [
        ("0785", [], 1),
        ("0785", [_ID, _OTHER_ID], 1),
        ("078", [_ID], 0),
        ("beacon", [_ID], 0),
    ],
    ids=["none", "several", "too short", "not hexadecimal"],
)
async def test_an_id_that_does_not_name_one_thing_changes_nothing(
    session, fake_server, capsys, typed_id, matching, list_requests
):
    fake_server.respond("GET", "/assets", body=_assets(*matching))

    output = await _type(session, capsys, f"asset delete {typed_id}")

    assert f"'{typed_id}'" in output
    assert fake_server.calls("GET", "/assets") == list_requests
    assert not [method for method, _, _ in fake_server.requests if method == "DELETE"]


async def test_one_bad_id_of_several_changes_nothing(session, fake_server, capsys):
    output = await _type(
        session,
        capsys,
        f"stage create payload {_ID} -l {_LISTENER_ID} -l {_OTHER_ID} -l beef",
    )

    assert "'beef'" in output
    assert fake_server.calls("POST", "/stages") == 0


@pytest.mark.parametrize("selector", ["AUDITOR", "0785"], ids=["name", "short ID"])
async def test_a_role_is_given_by_name_or_short_id(
    session, fake_server, capsys, selector
):
    role = wire_payload(RoleModel, role_id=_ID, name="AUDITOR")
    fake_server.respond("GET", "/roles", body=[role])
    fake_server.respond(
        "GET",
        f"/roles/{_ID}",
        body=wire_payload(RoleModel, role_id=_ID, name="AUDITOR"),
    )

    await _type(session, capsys, f"role info {selector}")

    assert fake_server.calls("GET", f"/roles/{_ID}") == 1


@pytest.mark.parametrize(
    "write_id",
    [
        lambda session_id: session_id.hex[:8].upper(),
        lambda session_id: str(session_id).upper(),
        lambda session_id: session_id.hex,
    ],
    ids=["short", "upper case", "no dashes"],
)
async def test_client_sessions_are_given_by_any_form_of_their_id(
    session, fake_server, capsys, write_id
):
    typed_id = write_id(session.client_session_id)

    await _type(session, capsys, f'session describe {typed_id} "lab"')

    assert session.description == "lab"
