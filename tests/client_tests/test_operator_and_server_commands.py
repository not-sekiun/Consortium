import asyncio
import uuid

import aiohttp
import pytest
from prompt_toolkit.completion import CompleteEvent
from prompt_toolkit.document import Document

from consortium.api.models.remote_provider_models import (
    RemoteProviderModel,
    RemoteProviderSummaryModel,
)
from consortium.api.models.server_models import ServerConfigResponseModel
from consortium.api.models.user_account_models import UserAccountModel
from consortium.api.models.user_models import UserModel
from consortium.client.interpreters.home_interpreter import HomeInterpreter
from consortium.client.models.repl_state_model import ReplState
from consortium.client.ui.formatters import format_datetime_as_human_readable_str
from tests.client_tests.completions import completions_for
from tests.client_tests.conftest import connect_session, typed_input
from tests.client_tests.wire_payloads import wire_payload

pytestmark = pytest.mark.anyio

# The server, remote_provider, user, user_account and role commands, typed at the home prompt against
# the in-memory server. Checks are on what the server received, what the user was shown,
# and which credentials the session logs in with afterwards.

_TIMESTAMP = "2026-11-25T00:00:00+00:00"
_USER_ID = "11111111-1111-4111-8111-111111111111"
_OWN_ACCOUNT_ID = "22222222-2222-4222-8222-222222222222"
_OTHER_ACCOUNT_ID = "33333333-3333-4333-8333-333333333333"
_ADVERSARIAL = "[/][bold red]pwn[/]"


def _role(name: str, permissions: list[str] | None = None) -> dict:
    # Stable IDs so a role reference compares equal wherever it is built. Version 4,
    # because the wire models require it.
    role_id = uuid.UUID(bytes=uuid.uuid5(uuid.NAMESPACE_OID, name).bytes, version=4)
    return {
        "role_id": str(role_id),
        "name": name,
        "description": f"{name} role",
        "permissions": permissions or [],
    }


_ROLES = [_role(name) for name in ("ADMIN", "OPERATOR", "SPECTATOR")]


def _user(username="alice", display_name="Alice", role="ADMIN") -> dict:
    return {
        "user_id": _USER_ID,
        "username": username,
        "display_name": display_name,
        "role": _role(role),
        "user_account": {"user_account_id": _OWN_ACCOUNT_ID, "username": username},
        "datetime_connected": _TIMESTAMP,
        "datetime_last_active": _TIMESTAMP,
    }


def _account(account_id=_OWN_ACCOUNT_ID, username="operator"):
    return {
        "user_account_id": account_id,
        "username": username,
        "role": _role("OPERATOR"),
    }


@pytest.fixture
async def session(client_sessions, fake_server):
    fake_server.respond("GET", "/roles/all", body=_ROLES)
    return await connect_session(client_sessions)


async def _type(session, *lines: str) -> None:
    interpreter = HomeInterpreter(client_session=session, repl_state=ReplState())
    with typed_input(*lines, "exit"):
        await asyncio.wait_for(interpreter.run(), 10)


def _shown(terminal) -> str:
    # Rich wraps long lines; join them so messages can be matched as one string.
    return " ".join(terminal.export_text().split())


def _sent(fake_server, method: str, path: str) -> list:
    return [body.get("json") for body in fake_server.bodies(method, path)]


async def _logs_in_with(session, fake_server) -> dict:
    # Logs the session's REST API in again, as a reconnect would.
    await session.rest_api.disconnect()
    await session.rest_api.connect()
    return fake_server.logins[-1]


async def test_sub_commands_complete_and_ids_come_from_the_server(session, fake_server):
    user_id, user_account_id = (
        "6f1e2d3c-4b5a-4968-8776-5a4b3c2d1e01",
        "1a2b3c4d-5e6f-4a7b-8c9d-0e1f2a3b4c02",
    )
    fake_server.respond(
        "GET", "/users/all", body=[wire_payload(UserModel, user_id=user_id)]
    )
    fake_server.respond(
        "GET",
        "/user-accounts/all",
        body=[wire_payload(UserAccountModel, user_account_id=user_account_id)],
    )
    interpreter = HomeInterpreter(client_session=session, repl_state=ReplState())

    async def completions(text):
        return {
            completion.text
            async for completion in interpreter.completer.get_completions_async(
                Document(text), CompleteEvent()
            )
        }

    assert await completions("server ") == {"config", "release"}
    assert await completions("remote_provider ") == {"list", "info"}
    assert await completions("user ") == {"list", "info", "rename", "logout"}
    assert await completions("user_account ") == {
        "list",
        "info",
        "create",
        "update",
        "delete",
        "logout",
    }
    assert await completions("user logout ") == {user_id}
    assert await completions("user_account delete ") == {user_account_id}


async def test_server_config_and_release_are_shown(session, fake_server, terminal):
    fake_server.respond(
        "GET",
        "/server/config",
        body=wire_payload(
            ServerConfigResponseModel,
            local_host="127.0.0.1",
            local_port=1337,
            remote_host_whitelist=["10.0.0.1"],
            remote_host_blacklist=[],
            server_header=_ADVERSARIAL,
            ssl_keyfile="[/]/key.pem",
            ssl_certfile=None,
        ),
    )
    fake_server.respond(
        "GET",
        "/server/release",
        body={"version": "1.0.0", "codename": "[/]", "datetime_released": _TIMESTAMP},
    )

    await _type(session, "server config", "server release")

    shown = _shown(terminal)
    for value in ("1337", "10.0.0.1", _ADVERSARIAL, "[/]/key.pem", "1.0.0"):
        assert value in shown
    assert format_datetime_as_human_readable_str(datetime_str=_TIMESTAMP) in shown


async def test_remote_providers_are_listed_and_one_is_shown_with_its_templates(
    session, fake_server, terminal
):
    provider_id = "44444444-4444-4444-8444-444444444444"
    fake_server.respond(
        "GET",
        "/remote-providers/all",
        body=[
            wire_payload(
                RemoteProviderSummaryModel,
                provider_id=provider_id,
                provider_name=_ADVERSARIAL,
                datetime_last_seen=_TIMESTAMP,
            ),
            wire_payload(RemoteProviderSummaryModel, provider_name="idle"),
        ],
    )
    fake_server.respond(
        "GET",
        f"/remote-providers/{provider_id}",
        body=wire_payload(
            RemoteProviderModel,
            provider_id=provider_id,
            provider_name="build-box",
            remote_address="ipv4:127.0.0.1:53124",
            registered_agent_templates=[
                {"agent_template_id": _USER_ID, "label": label, "name": label}
                for label in ("lab.one", "lab.two")
            ],
            registered_listener_templates=[
                {"listener_template_id": _USER_ID, "label": "lab.dns", "name": "DNS"}
            ],
        ),
    )

    await _type(session, "remote_provider list", f"remote_provider info {provider_id}")

    shown = _shown(terminal)
    for value in (
        _ADVERSARIAL,
        "idle",
        "build-box",
        "ipv4:127.0.0.1:53124",
        "lab.one",
        "lab.two",
        "lab.dns",
    ):
        assert value in shown


async def test_listing_remote_providers_refreshes_the_provider_ids_to_complete(
    session, fake_server
):
    def connect(provider_id):
        fake_server.respond(
            "GET",
            "/remote-providers/all",
            body=[wire_payload(RemoteProviderSummaryModel, provider_id=provider_id)],
        )

    interpreter = HomeInterpreter(client_session=session, repl_state=ReplState())

    async def completions():
        return {
            completion.text
            async for completion in interpreter.completer.get_completions_async(
                Document("remote_provider info "), CompleteEvent()
            )
        }

    connect(_USER_ID)
    assert await completions() == {_USER_ID}

    connect(_OTHER_ACCOUNT_ID)
    await _type(session, "remote_provider list")
    assert await completions() == {_OTHER_ACCOUNT_ID}


async def test_user_commands_reach_the_server_and_show_users_literally(
    session, fake_server, terminal
):
    user = _user(username=_ADVERSARIAL, display_name="[/]")
    fake_server.respond("GET", "/users/all", body=[user])
    fake_server.respond("GET", "/users/me", body=user)
    fake_server.respond("GET", f"/users/{_USER_ID}", body=user)
    fake_server.respond("PATCH", "/users/me", body=_user(display_name="Alice Cooper"))
    fake_server.respond(
        "PATCH", f"/users/{_USER_ID}", body=_user(display_name="Admin Alias")
    )

    await _type(
        session,
        "user list",
        "user info",
        f"user info {_USER_ID}",
        'user rename "Alice Cooper"',
        f'user rename {_USER_ID} "Admin Alias"',
        f"user logout {_USER_ID}",
    )

    shown = _shown(terminal)
    assert _ADVERSARIAL in shown
    assert _OWN_ACCOUNT_ID in shown
    assert "Alice Cooper" in shown and "Admin Alias" in shown
    assert fake_server.calls("GET", f"/users/{_USER_ID}") == 1
    assert _sent(fake_server, "PATCH", "/users/me") == [
        {"display_name": "Alice Cooper"}
    ]
    assert _sent(fake_server, "PATCH", f"/users/{_USER_ID}") == [
        {"display_name": "Admin Alias"}
    ]
    assert fake_server.calls("POST", f"/logout/user/{_USER_ID}") == 1


async def test_account_listing_and_info_never_show_passwords(
    session, fake_server, terminal
):
    account = _account(username=_ADVERSARIAL)
    fake_server.respond("GET", "/user-accounts/all", body=[account])
    fake_server.respond("GET", "/user-accounts/me", body=account)
    fake_server.respond("GET", f"/user-accounts/{_OWN_ACCOUNT_ID}", body=account)

    await _type(session, "user_account list", "user_account info")
    shown = _shown(terminal)
    assert _ADVERSARIAL in shown
    assert "Password" not in shown
    assert "********" not in shown


@pytest.mark.parametrize("sub_command", ["list", "info"])
async def test_account_listing_and_info_no_longer_accept_a_password_flag(
    session, fake_server, terminal, sub_command
):
    fake_server.respond("GET", "/user-accounts/all", body=[_account()])
    fake_server.respond("GET", "/user-accounts/me", body=_account())

    await _type(session, f"user_account {sub_command} -p")

    # The parser rejects the removed flag, so nothing is requested or shown.
    assert "Operator" not in terminal.export_text()
    assert _sent(fake_server, "GET", "/user-accounts/all") == []
    assert _sent(fake_server, "GET", "/user-accounts/me") == []


@pytest.mark.parametrize("role_argument", ["SPECTATOR", _role("SPECTATOR")["role_id"]])
async def test_creating_and_removing_accounts_refreshes_account_completions(
    session, fake_server, terminal, role_argument
):
    fake_server.respond(
        "POST", "/user-accounts", 201, _account(_OTHER_ACCOUNT_ID, "bob")
    )
    interpreter = HomeInterpreter(client_session=session, repl_state=ReplState())

    async def account_completions():
        return [
            completion
            async for completion in interpreter.completer.get_completions_async(
                Document("user_account delete "), CompleteEvent()
            )
        ]

    await account_completions()
    await _type(session, f"user_account create bob pw {role_argument}")
    await account_completions()
    await _type(session, f"user_account delete {_OTHER_ACCOUNT_ID}")
    await account_completions()
    await _type(session, f"user_account logout {_OTHER_ACCOUNT_ID}")

    # Roles can be named or given by ID; the server always receives the ID.
    assert _sent(fake_server, "POST", "/user-accounts") == [
        {"username": "bob", "password": "pw", "role_id": _role("SPECTATOR")["role_id"]}
    ]
    assert fake_server.calls("DELETE", f"/user-accounts/{_OTHER_ACCOUNT_ID}") == 1
    assert fake_server.calls("POST", f"/logout/user-account/{_OTHER_ACCOUNT_ID}") == 1
    # Each change made the next completion request fetch the accounts again.
    assert fake_server.calls("GET", "/user-accounts/all") == 3
    assert "bob" in _shown(terminal)


@pytest.mark.parametrize(
    "line",
    [
        "user_account create bob pw ROOT",
        f"user_account update {_OTHER_ACCOUNT_ID} -r ROOT",
    ],
)
async def test_an_unknown_role_lists_the_roles_and_sends_nothing(
    session, fake_server, terminal, line
):
    await _type(session, line)

    shown = _shown(terminal)
    assert "ROOT" in shown
    assert all(role["name"] in shown for role in _ROLES)
    assert fake_server.bodies("POST", "/user-accounts") == []
    assert fake_server.bodies("PATCH", f"/user-accounts/{_OTHER_ACCOUNT_ID}") == []


@pytest.mark.parametrize(
    "line",
    [
        "user_account update",
        "user_account update -r ADMIN",
        "user_account update -p new",
        "user_account update -o old",
        f"user_account update {_OTHER_ACCOUNT_ID} -o old",
    ],
    ids=[
        "no-fields",
        "own-role",
        "new-password-only",
        "old-password-only",
        "old-password-by-id",
    ],
)
async def test_invalid_account_updates_are_refused_before_any_request(
    session, fake_server, terminal, line
):
    await _type(session, line)

    assert "[-]" in _shown(terminal)
    assert fake_server.bodies("PATCH", "/user-accounts/me") == []
    assert fake_server.bodies("PATCH", f"/user-accounts/{_OTHER_ACCOUNT_ID}") == []


async def test_updating_your_own_account_changes_the_credentials_you_log_in_with(
    session, fake_server
):
    fake_server.respond("PATCH", "/user-accounts/me", body=_account(username="renamed"))

    await _type(session, "user_account update -u renamed -o operator-password -p new")

    assert _sent(fake_server, "PATCH", "/user-accounts/me") == [
        {
            "username": "renamed",
            "password": {"old_password": "operator-password", "new_password": "new"},
        }
    ]
    assert session.username == "renamed"
    assert await _logs_in_with(session, fake_server) == {
        "username": "renamed",
        "password": "new",
    }


async def test_a_username_only_update_keeps_the_password_you_log_in_with(
    session, fake_server
):
    # The response carries no plaintext password; the session keeps what it had.
    fake_server.respond(
        "PATCH",
        "/user-accounts/me",
        body=_account(username="renamed"),
    )

    await _type(session, "user_account update -u renamed")

    assert await _logs_in_with(session, fake_server) == {
        "username": "renamed",
        "password": "operator-password",
    }


@pytest.mark.parametrize(
    ("account_id", "own_account_lookup", "expected_login"),
    [
        # Updating your own account by ID also updates your credentials.
        (_OWN_ACCOUNT_ID, "ok", {"username": "by-id", "password": "id-password"}),
        # Another account's update leaves your credentials alone.
        (
            _OTHER_ACCOUNT_ID,
            "ok",
            {"username": "operator", "password": "operator-password"},
        ),
        # If your own account cannot be looked up the update still succeeds.
        (
            _OWN_ACCOUNT_ID,
            "forbidden",
            {"username": "operator", "password": "operator-password"},
        ),
    ],
)
async def test_updating_an_account_by_id_syncs_credentials_only_for_your_own(
    session, fake_server, terminal, account_id, own_account_lookup, expected_login
):
    fake_server.respond(
        "PATCH", f"/user-accounts/{account_id}", body=_account(account_id, "by-id")
    )
    if own_account_lookup == "ok":
        fake_server.respond("GET", "/user-accounts/me", body=_account())
    else:
        fake_server.fail("GET", "/user-accounts/me", 403, "FORBIDDEN", "Denied")

    await _type(
        session, f"user_account update {account_id} -u by-id -p id-password -r ADMIN"
    )

    assert _sent(fake_server, "PATCH", f"/user-accounts/{account_id}") == [
        {
            "username": "by-id",
            "password": "id-password",
            "role_id": _role("ADMIN")["role_id"],
        }
    ]
    assert await _logs_in_with(session, fake_server) == expected_login


async def test_a_role_only_update_does_not_look_up_your_account(session, fake_server):
    fake_server.respond("PATCH", f"/user-accounts/{_OWN_ACCOUNT_ID}", body=_account())

    await _type(session, f"user_account update {_OWN_ACCOUNT_ID} -r OPERATOR")

    assert fake_server.calls("GET", "/user-accounts/me") == 0


@pytest.mark.parametrize(
    ("line", "path", "warns"),
    [
        ("user_account update -o operator-password -p new", "/user-accounts/me", True),
        (
            f"user_account update {_OTHER_ACCOUNT_ID} -p new",
            f"/user-accounts/{_OTHER_ACCOUNT_ID}",
            True,
        ),
        ("user_account update -u bob", "/user-accounts/me", False),
    ],
)
async def test_a_password_change_lost_in_transit_warns_and_keeps_old_credentials(
    session, fake_server, terminal, line, path, warns
):
    fake_server.refuse("PATCH", path, aiohttp.ClientConnectionError("reset"))

    await _type(session, line)

    # Only a password change warns that it may or may not have been applied.
    assert ("[!]" in _shown(terminal)) is warns
    assert session.password.get_secret_value() == "operator-password"


async def test_roles_are_listed_and_shown_by_name(session, fake_server, terminal):
    auditor = _role("AUDITOR", ["READ_ALL_AGENTS", "READ_ALL_LISTENERS"])
    fake_server.respond("GET", "/roles/all", body=[auditor, _role("ADMIN")])
    fake_server.respond("GET", f"/roles/{auditor['role_id']}", body=auditor)

    await _type(session, "role list", "role info AUDITOR", "role info ROOT")

    shown = _shown(terminal)
    assert auditor["role_id"] in shown
    assert "AUDITOR role" in shown
    assert "READ_ALL_AGENTS" in shown and "READ_ALL_LISTENERS" in shown
    # An unknown role name lists the known ones instead of asking the server.
    assert "ROOT" in shown
    assert fake_server.calls("GET", f"/roles/{auditor['role_id']}") == 1


async def test_role_ids_are_completed_and_follow_changes(session, fake_server):
    admin, auditor, guest = _role("ADMIN"), _role("AUDITOR"), _role("GUEST")
    interpreter = HomeInterpreter(client_session=session, repl_state=ReplState())

    def serve(*roles):
        fake_server.respond("GET", "/roles/all", body=list(roles))
        return {role["role_id"] for role in roles}

    shown = serve(admin)
    for sub_command in ("info", "update", "delete"):
        assert await completions_for(interpreter, f"role {sub_command} ") == shown

    fake_server.respond("POST", "/roles", 201, auditor)
    shown = serve(admin, auditor)
    await _type(session, "role create AUDITOR")
    assert await completions_for(interpreter, "role info ") == shown

    fake_server.respond("DELETE", f"/roles/{auditor['role_id']}", 204)
    await _type(session, f"role delete {auditor['role_id']}")
    shown = serve(admin)
    assert await completions_for(interpreter, "role info ") == shown

    # Created by somebody else, which only a listing notices.
    shown = serve(admin, guest)
    await _type(session, "role list")
    assert await completions_for(interpreter, "role info ") == shown


async def test_role_changes_reach_the_server(session, fake_server, terminal):
    auditor = _role("AUDITOR", ["READ_ALL_AGENTS"])
    role_path = f"/roles/{auditor['role_id']}"
    fake_server.respond("GET", "/roles/all", body=[auditor])
    fake_server.respond("POST", "/roles", 201, auditor)
    fake_server.respond("PATCH", role_path, body={**auditor, "name": "AUDIT"})

    await _type(
        session,
        'role create AUDITOR -d "Reads agents" -p READ_ALL_AGENTS',
        "role update AUDITOR",
        "role update AUDITOR -n AUDIT",
        "role update AUDITOR --clear-permissions",
        f"role delete {auditor['role_id']}",
    )

    assert _sent(fake_server, "POST", "/roles") == [
        {
            "name": "AUDITOR",
            "description": "Reads agents",
            "permissions": ["READ_ALL_AGENTS"],
        }
    ]
    # The update with no fields was refused locally; the others sent only their field.
    assert _sent(fake_server, "PATCH", role_path) == [
        {"name": "AUDIT"},
        {"permissions": []},
    ]
    assert fake_server.calls("DELETE", role_path) == 1
    assert "[-]" in _shown(terminal)


async def test_permission_groups_are_expanded_before_they_are_sent(
    session, fake_server, terminal
):
    auditor = _role("AUDITOR", ["READ_SERVER_CONFIG", "READ_SERVER_RELEASE"])
    role_path = f"/roles/{auditor['role_id']}"
    fake_server.respond("GET", "/roles/all", body=[auditor])
    fake_server.respond("POST", "/roles", 201, auditor)
    fake_server.respond("PATCH", role_path, body={**auditor, "permissions": ["ALL"]})

    await _type(
        session,
        "role create AUDITOR -p server:read",
        "role create AUDITOR -p nonsense",
        "role update AUDITOR -p ALL",
        "role update AUDITOR -p nonsense",
    )

    # The unknown name was refused locally, for both commands.
    assert [body["permissions"] for body in _sent(fake_server, "POST", "/roles")] == [
        ["READ_SERVER_CONFIG", "READ_SERVER_RELEASE"]
    ]
    assert _sent(fake_server, "PATCH", role_path) == [{"permissions": ["ALL"]}]
    assert "nonsense" in _shown(terminal)
