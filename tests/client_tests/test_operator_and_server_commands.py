from __future__ import annotations

import uuid
from types import MethodType, SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from pydantic import SecretStr
from rich.console import Console

import consortium.client.commands.core_commands.role as role_module
import consortium.client.commands.core_commands.server as server_module
import consortium.client.commands.core_commands.user as user_module
import consortium.client.commands.core_commands.user_account as user_account_module
from consortium.client.client_session import ClientSession
from consortium.client.commands.core_commands.role import RoleCommand
from consortium.client.commands.core_commands.server import ServerCommand
from consortium.client.commands.core_commands.user import UserCommand
from consortium.client.commands.core_commands.user_account import UserAccountCommand
from consortium.client.exceptions.rest_api_exceptions import (
    RestAPIConnectionError,
    RestAPIOperationError,
)
from consortium.client.models.interpreter_signal_models import ContinueSignal
from consortium.client.repl_interface.autocompletes import Autocomplete


def _role(name: str) -> dict[str, str]:
    # Stable IDs so a role reference compares equal wherever it is built.
    return {
        "role_id": str(uuid.uuid5(uuid.NAMESPACE_OID, name)),
        "name": name,
        "description": "",
    }


ROLES = [_role(name) for name in ("ADMIN", "OPERATOR", "SPECTATOR")]

pytestmark = pytest.mark.anyio


@pytest.fixture(scope="session")
def anyio_backend():
    return "asyncio"


def _make_context(
    rest_api: AsyncMock,
    parsed_args,
    completion_store=None,
    username: str = "alice",
    password: str = "old",
):
    rest_api.username = username
    rest_api.password = SecretStr(password)
    client_session = SimpleNamespace(
        rest_api=rest_api,
        completion_store=completion_store,
        username=username,
        password=rest_api.password,
    )
    client_session.update_credentials = MethodType(
        ClientSession.update_credentials, client_session
    )
    return SimpleNamespace(
        client_session=client_session,
        parsed_args=parsed_args,
    )


def _capture_console(monkeypatch, module) -> Console:
    capture_console = Console(record=True, width=160, force_terminal=False)
    monkeypatch.setattr(module, "console", capture_console)
    return capture_console


def test_operator_and_server_command_parsers_and_autocompletes():
    server_cmd = ServerCommand()
    assert server_cmd.name == "server"
    assert server_cmd.autocompletes == {"config": None, "release": None}

    user_cmd = UserCommand()
    assert user_cmd.name == "user"
    assert user_cmd.autocompletes == {
        "list": None,
        "info": {Autocomplete.USER_ID: None},
        "rename": {Autocomplete.USER_ID: None},
        "logout": {Autocomplete.USER_ID: None},
    }

    ua_cmd = UserAccountCommand()
    assert ua_cmd.name == "user_account"
    assert ua_cmd.autocompletes == {
        "list": None,
        "info": {Autocomplete.USER_ACCOUNT_ID: None},
        "create": None,
        "update": {Autocomplete.USER_ACCOUNT_ID: None},
        "delete": {Autocomplete.USER_ACCOUNT_ID: None},
        "logout": {Autocomplete.USER_ACCOUNT_ID: None},
    }


async def test_server_config_and_release_commands(monkeypatch):
    capture = _capture_console(monkeypatch, server_module)
    cmd = ServerCommand()
    rest_api = AsyncMock()
    rest_api.get_server_config.return_value = {
        "local_host": "127.0.0.1",
        "local_port": 1337,
        "remote_host_whitelist": ["10.0.0.1", "10.0.0.2"],
        "remote_host_blacklist": [],
        "server_header": None,
        "ssl_keyfile": "/tmp/key.pem",
        "ssl_certfile": None,
    }

    parsed = cmd.parse_arguments(["config"])
    signal = await cmd.run(_make_context(rest_api, parsed))
    assert isinstance(signal, ContinueSignal)
    rest_api.get_server_config.assert_awaited_once()
    config_out = capture.export_text()
    assert "127.0.0.1" in config_out
    assert "1337" in config_out
    assert "10.0.0.1" in config_out
    assert "/tmp/key.pem" in config_out

    rest_api.get_server_release.return_value = {
        "version": "0.1.0a1",
        "codename": "Dawn",
        "datetime_released": None,
    }
    parsed = cmd.parse_arguments(["release"])
    signal = await cmd.run(_make_context(rest_api, parsed))
    assert isinstance(signal, ContinueSignal)
    rest_api.get_server_release.assert_awaited_once()
    release_out = capture.export_text()
    assert "0.1.0a1" in release_out
    assert "Dawn" in release_out
    assert "Unknown" in release_out

    rest_api.get_server_release.return_value = {
        "version": "1.0.0",
        "codename": "Apex",
        "datetime_released": "2026-11-25T00:00:00+00:00",
    }
    await cmd.run(_make_context(rest_api, cmd.parse_arguments(["release"])))
    release_out = capture.export_text()
    assert "2026-11-25 00:00:00" in release_out


async def test_user_commands_execution(monkeypatch, capsys):
    capture = _capture_console(monkeypatch, user_module)
    cmd = UserCommand()
    rest_api = AsyncMock()
    sample_user = {
        "user_id": "11111111-1111-4111-8111-111111111111",
        "username": "alice",
        "display_name": "Alice",
        "role": _role("ADMIN"),
        "user_account": {
            "user_account_id": "22222222-2222-4222-8222-222222222222",
            "username": "alice",
        },
        "datetime_connected": "2026-11-25T00:00:00+00:00",
        "datetime_last_active": "2026-11-25T01:00:00+00:00",
    }

    # list
    rest_api.get_all_users_info.return_value = [sample_user]
    signal = await cmd.run(_make_context(rest_api, cmd.parse_arguments(["list"])))
    assert isinstance(signal, ContinueSignal)
    rest_api.get_all_users_info.assert_awaited_once()
    assert "11111111-1111-4111-8111-111111111111" in capture.export_text()

    # info (own)
    rest_api.get_own_user_info.return_value = sample_user
    await cmd.run(_make_context(rest_api, cmd.parse_arguments(["info"])))
    rest_api.get_own_user_info.assert_awaited_once()
    assert "22222222-2222-4222-8222-222222222222" in capture.export_text()

    # info (by ID)
    rest_api.get_user_info_by_user_id.return_value = sample_user
    await cmd.run(
        _make_context(
            rest_api,
            cmd.parse_arguments(["info", "11111111-1111-4111-8111-111111111111"]),
        )
    )
    rest_api.get_user_info_by_user_id.assert_awaited_once_with(
        user_id="11111111-1111-4111-8111-111111111111"
    )

    # rename (own)
    rest_api.update_own_user_display_name.return_value = {
        **sample_user,
        "display_name": "Alice Cooper",
    }
    await cmd.run(
        _make_context(rest_api, cmd.parse_arguments(["rename", "Alice Cooper"]))
    )
    rest_api.update_own_user_display_name.assert_awaited_once_with(
        display_name="Alice Cooper"
    )
    assert "Alice Cooper" in capsys.readouterr().out

    # rename (by ID)
    rest_api.update_user_display_name_by_user_id.return_value = {
        **sample_user,
        "display_name": "Admin Alias",
    }
    await cmd.run(
        _make_context(
            rest_api,
            cmd.parse_arguments(
                ["rename", "11111111-1111-4111-8111-111111111111", "Admin Alias"]
            ),
        )
    )
    rest_api.update_user_display_name_by_user_id.assert_awaited_once_with(
        user_id="11111111-1111-4111-8111-111111111111",
        display_name="Admin Alias",
    )
    assert "Admin Alias" in capsys.readouterr().out

    # logout
    await cmd.run(
        _make_context(
            rest_api,
            cmd.parse_arguments(["logout", "11111111-1111-4111-8111-111111111111"]),
        )
    )
    rest_api.logout_user_by_user_id.assert_awaited_once_with(
        user_id="11111111-1111-4111-8111-111111111111"
    )
    assert "Logged out user" in capsys.readouterr().out


async def test_user_account_read_and_password_masking(monkeypatch):
    capture = _capture_console(monkeypatch, user_account_module)
    cmd = UserAccountCommand()
    rest_api = AsyncMock()
    account = {
        "user_account_id": "22222222-2222-4222-8222-222222222222",
        "username": "alice",
        "password": "top-secret-password",
        "role": _role("OPERATOR"),
    }

    # list masks password by default
    rest_api.get_all_user_accounts.return_value = [account]
    await cmd.run(_make_context(rest_api, cmd.parse_arguments(["list"])))
    list_out = capture.export_text()
    assert "alice" in list_out
    assert "top-secret-password" not in list_out

    # list -p reveals password
    await cmd.run(_make_context(rest_api, cmd.parse_arguments(["list", "-p"])))
    assert "top-secret-password" in capture.export_text()

    # info (own) masks password by default
    capture = _capture_console(monkeypatch, user_account_module)
    rest_api.get_own_user_account.return_value = account
    await cmd.run(_make_context(rest_api, cmd.parse_arguments(["info"])))
    rest_api.get_own_user_account.assert_awaited_once()
    info_out = capture.export_text()
    assert "********" in info_out
    assert "top-secret-password" not in info_out

    # info (by ID) with -p reveals password
    rest_api.get_user_account_by_user_account_id.return_value = account
    await cmd.run(
        _make_context(
            rest_api,
            cmd.parse_arguments(["info", "22222222-2222-4222-8222-222222222222", "-p"]),
        )
    )
    rest_api.get_user_account_by_user_account_id.assert_awaited_once_with(
        user_account_id="22222222-2222-4222-8222-222222222222"
    )
    assert "top-secret-password" in capture.export_text()

    # Passwords with emoji shortcodes or trailing backslashes stay literal
    literal_account = {
        "user_account_id": "22222222-2222-4222-8222-222222222222",
        "username": "alice",
        "password": "secret:smile:value\\",
        "role": _role("OPERATOR"),
    }
    capture = _capture_console(monkeypatch, user_account_module)
    rest_api.get_all_user_accounts.return_value = [literal_account]
    rest_api.get_own_user_account.return_value = literal_account
    await cmd.run(_make_context(rest_api, cmd.parse_arguments(["list", "-p"])))
    await cmd.run(_make_context(rest_api, cmd.parse_arguments(["info", "-p"])))
    literal_out = capture.export_text()
    assert literal_out.count("secret:smile:value\\") == 2
    assert "😄" not in literal_out
    assert "secret:smile:value\\\\" not in literal_out


async def test_user_account_unknown_role_lists_available_roles(capsys):
    cmd = UserAccountCommand()
    rest_api = AsyncMock()
    rest_api.get_all_roles.return_value = ROLES

    await cmd.run(
        _make_context(rest_api, cmd.parse_arguments(["create", "bob", "pw", "ROOT"]))
    )
    await cmd.run(
        _make_context(
            rest_api,
            cmd.parse_arguments(
                ["update", "33333333-3333-4333-8333-333333333333", "-r", "ROOT"]
            ),
        )
    )

    rest_api.create_user_account.assert_not_awaited()
    rest_api.update_user_account_by_user_account_id.assert_not_awaited()
    assert (
        capsys.readouterr().out.count(
            "Unknown role 'ROOT'. Available roles: ADMIN, OPERATOR, SPECTATOR."
        )
        == 2
    )


async def test_user_account_create_by_role_id(capsys):
    cmd = UserAccountCommand()
    rest_api = AsyncMock()
    rest_api.get_all_roles.return_value = ROLES
    role_id = _role("OPERATOR")["role_id"]
    rest_api.create_user_account.return_value = {
        "user_account_id": "33333333-3333-4333-8333-333333333333",
        "username": "bob",
        "password": "pw",
        "role": _role("OPERATOR"),
    }

    await cmd.run(
        _make_context(rest_api, cmd.parse_arguments(["create", "bob", "pw", role_id]))
    )

    rest_api.create_user_account.assert_awaited_once_with(
        username="bob", password=SecretStr("pw"), role_id=role_id
    )
    assert "'OPERATOR'" in capsys.readouterr().out


async def test_user_account_create_delete_logout_and_invalidation(capsys):
    cmd = UserAccountCommand()
    rest_api = AsyncMock()
    completion_store = SimpleNamespace(invalidate=Mock())

    # create
    rest_api.get_all_roles.return_value = ROLES
    rest_api.create_user_account.return_value = {
        "user_account_id": "33333333-3333-4333-8333-333333333333",
        "username": "bob",
        "password": "pw",
        "role": _role("SPECTATOR"),
    }
    await cmd.run(
        _make_context(
            rest_api,
            cmd.parse_arguments(["create", "bob", "pw", "SPECTATOR"]),
            completion_store=completion_store,
        )
    )
    rest_api.create_user_account.assert_awaited_once_with(
        username="bob",
        password=SecretStr("pw"),
        role_id=_role("SPECTATOR")["role_id"],
    )
    completion_store.invalidate.assert_called_once_with(Autocomplete.USER_ACCOUNT_ID)
    assert "Created user account 'bob'" in capsys.readouterr().out

    # delete
    completion_store.invalidate.reset_mock()
    await cmd.run(
        _make_context(
            rest_api,
            cmd.parse_arguments(["delete", "33333333-3333-4333-8333-333333333333"]),
            completion_store=completion_store,
        )
    )
    rest_api.delete_user_account_by_user_account_id.assert_awaited_once_with(
        user_account_id="33333333-3333-4333-8333-333333333333"
    )
    completion_store.invalidate.assert_called_once_with(Autocomplete.USER_ACCOUNT_ID)
    assert "Deleted user account" in capsys.readouterr().out

    # logout
    await cmd.run(
        _make_context(
            rest_api,
            cmd.parse_arguments(["logout", "33333333-3333-4333-8333-333333333333"]),
        )
    )
    rest_api.logout_user_account_by_user_account_id.assert_awaited_once_with(
        user_account_id="33333333-3333-4333-8333-333333333333"
    )
    assert "Logged out all active sessions" in capsys.readouterr().out


async def test_user_account_update_paths_and_validation(capsys):
    cmd = UserAccountCommand()
    rest_api = AsyncMock()
    rest_api.get_all_roles.return_value = ROLES
    rest_api.update_own_user_account.return_value = {
        "user_account_id": "22222222-2222-4222-8222-222222222222",
        "username": "alice2",
        "password": "new",
        "role": _role("OPERATOR"),
    }
    rest_api.update_user_account_by_user_account_id.return_value = {
        "user_account_id": "33333333-3333-4333-8333-333333333333",
        "username": "bob2",
        "password": "new",
        "role": _role("ADMIN"),
    }

    # No fields -> error, no request
    await cmd.run(_make_context(rest_api, cmd.parse_arguments(["update"])))
    assert "At least one field to update" in capsys.readouterr().out
    rest_api.update_own_user_account.assert_not_awaited()

    # Own update with --role -> error
    await cmd.run(
        _make_context(rest_api, cmd.parse_arguments(["update", "-r", "ADMIN"]))
    )
    assert "Cannot update role" in capsys.readouterr().out
    rest_api.update_own_user_account.assert_not_awaited()

    # Own update with --password without --old-password -> error
    await cmd.run(_make_context(rest_api, cmd.parse_arguments(["update", "-p", "new"])))
    assert "--old-password is required" in capsys.readouterr().out
    rest_api.update_own_user_account.assert_not_awaited()

    # Own update with --old-password without --password -> error
    await cmd.run(_make_context(rest_api, cmd.parse_arguments(["update", "-o", "old"])))
    assert "--password is required" in capsys.readouterr().out
    rest_api.update_own_user_account.assert_not_awaited()

    # By-ID update with --old-password -> error
    await cmd.run(
        _make_context(
            rest_api,
            cmd.parse_arguments(
                ["update", "33333333-3333-4333-8333-333333333333", "-o", "old"]
            ),
        )
    )
    assert "--old-password is only used" in capsys.readouterr().out
    rest_api.update_user_account_by_user_account_id.assert_not_awaited()

    # Own update with username + old/new password
    await cmd.run(
        _make_context(
            rest_api,
            cmd.parse_arguments(["update", "-u", "alice2", "-o", "old", "-p", "new"]),
        )
    )
    rest_api.update_own_user_account.assert_awaited_once_with(
        username="alice2",
        old_password=SecretStr("old"),
        new_password=SecretStr("new"),
    )
    assert "Updated user account 'alice2'" in capsys.readouterr().out

    # By-ID update with username, password, role (different account leaves creds alone)
    rest_api.get_own_user_account.return_value = {
        "user_account_id": "22222222-2222-4222-8222-222222222222",
        "username": "alice2",
        "password": "new",
        "role": _role("OPERATOR"),
    }
    context = _make_context(
        rest_api,
        cmd.parse_arguments(
            [
                "update",
                "33333333-3333-4333-8333-333333333333",
                "-u",
                "bob2",
                "-p",
                "new",
                "-r",
                "ADMIN",
            ]
        ),
        username="alice2",
        password="old",
    )
    await cmd.run(context)
    rest_api.update_user_account_by_user_account_id.assert_awaited_once_with(
        user_account_id="33333333-3333-4333-8333-333333333333",
        username="bob2",
        password=SecretStr("new"),
        role_id=_role("ADMIN")["role_id"],
    )
    assert context.client_session.username == "alice2"
    assert context.client_session.password == SecretStr("old")
    assert rest_api.username == "alice2"
    assert rest_api.password == SecretStr("old")
    assert "Updated user account 'bob2'" in capsys.readouterr().out


async def test_user_account_update_syncs_local_credentials_for_own_account():
    cmd = UserAccountCommand()
    rest_api = AsyncMock()
    rest_api.get_all_roles.return_value = ROLES
    own_id = "22222222-2222-4222-8222-222222222222"

    # Own update via /me updates both ClientSession and RestAPI credentials.
    rest_api.update_own_user_account.return_value = {
        "user_account_id": own_id,
        "username": "alice_renamed",
        "password": "new_password",
        "role": _role("OPERATOR"),
    }
    context = _make_context(
        rest_api,
        cmd.parse_arguments(
            [
                "update",
                "-u",
                "alice_renamed",
                "-o",
                "old_password",
                "-p",
                "new_password",
            ]
        ),
        username="alice",
        password="old_password",
    )
    await cmd.run(context)
    assert context.client_session.username == "alice_renamed"
    assert context.client_session.password == SecretStr("new_password")
    assert rest_api.username == "alice_renamed"
    assert rest_api.password == SecretStr("new_password")

    # Updating own account by ID also syncs both ClientSession and RestAPI credentials.
    rest_api.update_user_account_by_user_account_id.return_value = {
        "user_account_id": own_id,
        "username": "alice_by_id",
        "password": "id_password",
        "role": _role("ADMIN"),
    }
    rest_api.get_own_user_account.return_value = {
        "user_account_id": own_id,
        "username": "alice_by_id",
        "password": "id_password",
        "role": _role("ADMIN"),
    }
    context = _make_context(
        rest_api,
        cmd.parse_arguments(
            ["update", own_id, "-u", "alice_by_id", "-p", "id_password"]
        ),
        username="alice_renamed",
        password="new_password",
    )
    await cmd.run(context)
    assert context.client_session.username == "alice_by_id"
    assert context.client_session.password == SecretStr("id_password")
    assert rest_api.username == "alice_by_id"
    assert rest_api.password == SecretStr("id_password")

    # Role-only by-ID update does not query /me or alter credentials.
    rest_api.get_own_user_account.reset_mock()
    context = _make_context(
        rest_api,
        cmd.parse_arguments(["update", own_id, "-r", "OPERATOR"]),
        username="alice_by_id",
        password="id_password",
    )
    await cmd.run(context)
    rest_api.get_own_user_account.assert_not_awaited()

    # Best-effort self-check tolerates REST errors on /me without failing the update.
    rest_api.get_own_user_account.side_effect = RestAPIOperationError(
        403, "FORBIDDEN", "Denied", None
    )
    context = _make_context(
        rest_api,
        cmd.parse_arguments(["update", own_id, "-u", "alice_no_me"]),
        username="alice_by_id",
        password="id_password",
    )
    await cmd.run(context)
    assert context.client_session.username == "alice_by_id"


async def test_user_account_update_syncs_the_sent_password_not_the_response():
    cmd = UserAccountCommand()
    rest_api = AsyncMock()
    # Once passwords are hashed the response carries no plaintext password.
    rest_api.update_own_user_account.return_value = {
        "user_account_id": "22222222-2222-4222-8222-222222222222",
        "username": "alice",
        "role": _role("OPERATOR"),
    }

    context = _make_context(
        rest_api,
        cmd.parse_arguments(["update", "-o", "old", "-p", "new_password"]),
    )
    await cmd.run(context)
    assert context.client_session.password == SecretStr("new_password")
    assert rest_api.password == SecretStr("new_password")

    # A username-only update keeps the stored password.
    context = _make_context(
        rest_api,
        cmd.parse_arguments(["update", "-u", "alice"]),
        password="kept_password",
    )
    await cmd.run(context)
    assert context.client_session.password == SecretStr("kept_password")


@pytest.mark.parametrize(
    "arguments, rest_method",
    [
        (["update", "-o", "old", "-p", "new"], "update_own_user_account"),
        (
            ["update", "33333333-3333-4333-8333-333333333333", "-p", "new"],
            "update_user_account_by_user_account_id",
        ),
    ],
)
async def test_user_account_password_update_warns_when_connection_is_lost(
    monkeypatch, arguments, rest_method
):
    cmd = UserAccountCommand()
    rest_api = AsyncMock()
    getattr(rest_api, rest_method).side_effect = RestAPIConnectionError(
        method="PATCH", url="http://localhost/user-accounts"
    )
    print_warning = Mock()
    monkeypatch.setattr(user_account_module, "print_warning", print_warning)

    context = _make_context(rest_api, cmd.parse_arguments(arguments))
    with pytest.raises(RestAPIConnectionError):
        await cmd.run(context)

    print_warning.assert_called_once()
    assert "may or may not have been applied" in print_warning.call_args.args[0]
    assert context.client_session.password == SecretStr("old")


async def test_user_account_username_update_does_not_warn_when_connection_is_lost(
    monkeypatch,
):
    cmd = UserAccountCommand()
    rest_api = AsyncMock()
    rest_api.update_own_user_account.side_effect = RestAPIConnectionError(
        method="PATCH", url="http://localhost/user-accounts/me"
    )
    print_warning = Mock()
    monkeypatch.setattr(user_account_module, "print_warning", print_warning)

    context = _make_context(rest_api, cmd.parse_arguments(["update", "-u", "bob"]))
    with pytest.raises(RestAPIConnectionError):
        await cmd.run(context)

    print_warning.assert_not_called()


async def test_rich_markup_literals_do_not_crash_user_account_or_server_commands(
    monkeypatch, capsys
):
    user_capture = _capture_console(monkeypatch, user_module)
    ua_capture = _capture_console(monkeypatch, user_account_module)
    server_capture = _capture_console(monkeypatch, server_module)

    rest_api = AsyncMock()
    adversarial = "[/][bold red]pwn[/]"

    user_cmd = UserCommand()
    user_record = {
        "user_id": "11111111-1111-4111-8111-111111111111",
        "username": adversarial,
        "display_name": "[/]",
        "role": _role("[/]"),
        "user_account": {
            "user_account_id": "22222222-2222-4222-8222-222222222222",
            "username": adversarial,
        },
        "datetime_connected": "2026-11-25T00:00:00+00:00",
        "datetime_last_active": "2026-11-25T01:00:00+00:00",
    }
    rest_api.get_all_users_info.return_value = [user_record]
    rest_api.get_own_user_info.return_value = user_record
    rest_api.update_own_user_display_name.return_value = user_record

    await user_cmd.run(_make_context(rest_api, user_cmd.parse_arguments(["list"])))
    await user_cmd.run(_make_context(rest_api, user_cmd.parse_arguments(["info"])))
    await user_cmd.run(
        _make_context(rest_api, user_cmd.parse_arguments(["rename", "[/]"]))
    )
    user_out = user_capture.export_text()
    assert "[/]" in user_out
    assert adversarial in user_out
    assert "[/]" in capsys.readouterr().out

    ua_cmd = UserAccountCommand()
    account_record = {
        "user_account_id": "22222222-2222-4222-8222-222222222222",
        "username": adversarial,
        "password": "[/]secret",
        "role": _role("[/]"),
    }
    rest_api.get_all_user_accounts.return_value = [account_record]
    rest_api.get_own_user_account.return_value = account_record
    rest_api.create_user_account.return_value = account_record

    await ua_cmd.run(_make_context(rest_api, ua_cmd.parse_arguments(["list", "-p"])))
    await ua_cmd.run(_make_context(rest_api, ua_cmd.parse_arguments(["info", "-p"])))
    await ua_cmd.run(
        _make_context(
            rest_api,
            ua_cmd.parse_arguments(["create", adversarial, "[/]secret", "OPERATOR"]),
        )
    )
    ua_out = ua_capture.export_text()
    assert "[/]secret" in ua_out
    assert adversarial in ua_out
    assert adversarial in capsys.readouterr().out

    server_cmd = ServerCommand()
    rest_api.get_server_config.return_value = {
        "local_host": "127.0.0.1",
        "local_port": 1337,
        "remote_host_whitelist": ["[/]"],
        "remote_host_blacklist": [],
        "server_header": adversarial,
        "ssl_keyfile": "[/]/key.pem",
        "ssl_certfile": "[/]/cert.pem",
    }
    rest_api.get_server_release.return_value = {
        "version": "0.1.0",
        "codename": "[/]",
        "datetime_released": None,
    }
    await server_cmd.run(
        _make_context(rest_api, server_cmd.parse_arguments(["config"]))
    )
    await server_cmd.run(
        _make_context(rest_api, server_cmd.parse_arguments(["release"]))
    )
    server_out = server_capture.export_text()
    assert adversarial in server_out
    assert "[/]/key.pem" in server_out


def _full_role(name: str, permissions: list[str]) -> dict:
    return {**_role(name), "description": f"{name} role", "permissions": permissions}


async def test_role_list_and_info(monkeypatch, capsys):
    capture = _capture_console(monkeypatch, role_module)
    cmd = RoleCommand()
    rest_api = AsyncMock()
    auditor = _full_role("AUDITOR", ["READ_ALL_AGENTS", "READ_ALL_LISTENERS"])
    rest_api.get_all_roles.return_value = [auditor, _full_role("ADMIN", [])]
    rest_api.get_role_by_role_id.return_value = auditor

    await cmd.run(_make_context(rest_api, cmd.parse_arguments(["list"])))
    listed = capture.export_text()
    assert "AUDITOR" in listed and auditor["role_id"] in listed
    assert "AUDITOR role" in listed and "2" in listed

    await cmd.run(_make_context(rest_api, cmd.parse_arguments(["info", "AUDITOR"])))
    rest_api.get_role_by_role_id.assert_awaited_once_with(role_id=auditor["role_id"])
    info = capture.export_text()
    assert "READ_ALL_AGENTS" in info and "READ_ALL_LISTENERS" in info

    rest_api.get_role_by_role_id.reset_mock()
    await cmd.run(_make_context(rest_api, cmd.parse_arguments(["info", "ROOT"])))
    rest_api.get_role_by_role_id.assert_not_awaited()
    assert "Unknown role 'ROOT'. Available roles: AUDITOR, ADMIN." in (
        capsys.readouterr().out
    )


async def test_role_create_update_and_delete(capsys):
    cmd = RoleCommand()
    rest_api = AsyncMock()
    auditor = _full_role("AUDITOR", ["READ_ALL_AGENTS"])
    rest_api.get_all_roles.return_value = [auditor]
    rest_api.create_role.return_value = auditor
    rest_api.update_role_by_role_id.return_value = {**auditor, "name": "AUDIT"}

    await cmd.run(
        _make_context(
            rest_api,
            cmd.parse_arguments(
                ["create", "AUDITOR", "-d", "Reads agents", "-p", "READ_ALL_AGENTS"]
            ),
        )
    )
    rest_api.create_role.assert_awaited_once_with(
        name="AUDITOR", description="Reads agents", permissions=["READ_ALL_AGENTS"]
    )
    assert "Created role 'AUDITOR'" in capsys.readouterr().out

    # An update with no fields is rejected before any request.
    await cmd.run(_make_context(rest_api, cmd.parse_arguments(["update", "AUDITOR"])))
    rest_api.update_role_by_role_id.assert_not_awaited()
    assert "At least one field to update" in capsys.readouterr().out

    await cmd.run(
        _make_context(
            rest_api, cmd.parse_arguments(["update", "AUDITOR", "-n", "AUDIT"])
        )
    )
    rest_api.update_role_by_role_id.assert_awaited_once_with(
        role_id=auditor["role_id"], name="AUDIT", description=None, permissions=None
    )
    assert "Updated role 'AUDIT'" in capsys.readouterr().out

    rest_api.update_role_by_role_id.reset_mock()
    await cmd.run(
        _make_context(
            rest_api, cmd.parse_arguments(["update", "AUDITOR", "--clear-permissions"])
        )
    )
    rest_api.update_role_by_role_id.assert_awaited_once_with(
        role_id=auditor["role_id"], name=None, description=None, permissions=[]
    )

    await cmd.run(
        _make_context(rest_api, cmd.parse_arguments(["delete", auditor["role_id"]]))
    )
    rest_api.delete_role_by_role_id.assert_awaited_once_with(role_id=auditor["role_id"])
    assert "Deleted role" in capsys.readouterr().out
