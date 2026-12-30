import asyncio

import pytest

from consortium.api.models.credential_models import (
    CredentialModel,
    CredentialSecretModel,
    CredentialSightingModel,
)
from consortium.client.interpreters.home_interpreter import HomeInterpreter
from consortium.client.models.repl_state_model import ReplState
from tests.client_tests.conftest import connect_session, typed_input
from tests.client_tests.wire_payloads import wire_payload

pytestmark = pytest.mark.anyio

# The `credential` command typed at the home prompt against the in-memory server. Checks
# are on what the server received and what the user was shown.

_CRED_ID = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"


@pytest.fixture
async def session(client_sessions, fake_server):
    fake_server.respond("GET", "/roles", body=[])
    return await connect_session(client_sessions)


async def _type(session, *lines: str) -> None:
    interpreter = HomeInterpreter(client_session=session, repl_state=ReplState())
    with typed_input(*lines, "exit"):
        await asyncio.wait_for(interpreter.run(), 10)


def _shown(terminal) -> str:
    return " ".join(terminal.export_text().split())


def _sent(fake_server, method: str, path: str) -> list:
    return [body.get("json") for body in fake_server.bodies(method, path)]


async def test_list_shows_credentials(session, fake_server, terminal):
    fake_server.respond(
        "GET",
        "/credentials",
        body=[
            wire_payload(
                CredentialModel,
                credential_id=_CRED_ID,
                realm="CORP",
                username="root",
                secret_type="PASSWORD",
                status="VALID",
                tags=["prod"],
                sighting_count=2,
            )
        ],
    )
    await _type(session, "credential list")
    shown = _shown(terminal)
    assert "root" in shown
    assert "CORP" in shown
    assert "prod" in shown


async def test_secret_reveals_the_plaintext_with_a_warning(
    session, fake_server, terminal
):
    fake_server.respond(
        "GET",
        f"/credentials/{_CRED_ID}/secret",
        body=wire_payload(
            CredentialSecretModel,
            credential_id=_CRED_ID,
            username="root",
            secret_type="PASSWORD",
            secret="hunter2",
        ),
    )
    await _type(session, f"credential secret {_CRED_ID}")
    shown = _shown(terminal)
    assert "hunter2" in shown
    assert "Revealing" in shown


async def test_secret_is_shown_exactly_as_it_is(session, fake_server, terminal):
    # Longer than the terminal is wide, with a tab and trailing spaces.
    secret = f"-----BEGIN KEY-----\n{'A' * 300}\n\tend  "
    fake_server.respond(
        "GET",
        f"/credentials/{_CRED_ID}/secret",
        body=wire_payload(
            CredentialSecretModel,
            credential_id=_CRED_ID,
            secret_type="SSH_KEY",
            secret=secret,
        ),
    )
    await _type(session, f"credential secret {_CRED_ID}")
    assert f"\n{secret}\n" in terminal.export_text()


async def test_sightings_are_listed(session, fake_server, terminal):
    fake_server.respond(
        "GET",
        f"/credentials/{_CRED_ID}/sightings",
        body=[
            wire_payload(
                CredentialSightingModel,
                credential_id=_CRED_ID,
                host="DC01",
                origin="lsass",
            )
        ],
    )
    await _type(session, f"credential sightings {_CRED_ID}")
    shown = _shown(terminal)
    assert "DC01" in shown
    assert "lsass" in shown


async def test_update_sends_the_changed_fields(session, fake_server, terminal):
    fake_server.respond(
        "PATCH",
        f"/credentials/{_CRED_ID}",
        body=wire_payload(CredentialModel, credential_id=_CRED_ID, status="VALID"),
    )
    await _type(session, f"credential update {_CRED_ID} --status VALID --tag reused")
    sent = _sent(fake_server, "PATCH", f"/credentials/{_CRED_ID}")[-1]
    assert sent == {"status": "VALID", "tags": ["reused"]}
    assert "Updated credential" in _shown(terminal)


async def test_update_without_fields_is_rejected_client_side(
    session, fake_server, terminal
):
    await _type(session, f"credential update {_CRED_ID}")
    # Nothing was sent; the command refused before reaching the server.
    assert _sent(fake_server, "PATCH", f"/credentials/{_CRED_ID}") == []
    assert "At least one field" in _shown(terminal)


async def test_delete_removes_the_credential(session, fake_server, terminal):
    fake_server.respond("DELETE", f"/credentials/{_CRED_ID}", status=204, body=None)
    await _type(session, f"credential delete {_CRED_ID}")
    assert fake_server.calls("DELETE", f"/credentials/{_CRED_ID}") == 1
    assert "Deleted credential" in _shown(terminal)
