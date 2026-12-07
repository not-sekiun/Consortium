import asyncio
import io
import json
import sys
import uuid
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy import delete, select

from consortium.cli.commands import account
from consortium.cli.context import CLIContext
from consortium.cli.main import run
from consortium.cli.operations import (
    accounts,
    roles as role_operations,
)
from consortium.cli.output import (
    EXIT_ERROR,
    EXIT_OK,
    EXIT_USAGE,
    CLIUsageError,
)
from consortium.cli.ui import account_browser, widgets
from consortium.server.database.database_models import RoleDBModel, UserAccountDBModel
from consortium.server.exceptions.service_exceptions.database_service_exceptions import (
    PersistentDatabaseUnavailableError,
)
from consortium.server.objects.user_account_objects import UserPermissions
from tests.database_helpers import create_test_accounts


@pytest.fixture
def account_env(tmp_path, monkeypatch):
    """Temporary server data directory with a file-backed SQLite database and custom role."""
    monkeypatch.delenv("CONSORTIUM_DATABASE_URL", raising=False)
    data_dir = tmp_path / "server-data"
    data_dir.mkdir(parents=True)
    db_file = tmp_path / "consortium.db"
    db_url = f"sqlite+aiosqlite:///{db_file.as_posix()}"
    config_path = data_dir / "server_config.json"
    config_path.write_text(
        json.dumps(
            {
                "local_host": "127.0.0.1",
                "local_port": 9999,
                "remote_host_whitelist": [],
                "remote_host_blacklist": [],
                "server_header": None,
                "database": db_url,
            }
        ),
        encoding="utf-8",
    )

    contexts: list[CLIContext] = []

    def make_context(arguments):
        ctx = CLIContext(
            server_data_directory=data_dir,
            server_config_path=arguments.server_config,
        )
        contexts.append(ctx)
        return ctx

    async def seed():
        async with CLIContext(
            server_data_directory=data_dir, server_config_path=config_path
        ) as ctx:
            services = await ctx.open_database()
            await services.authorization_service.create_role(
                name="AUDITOR",
                description="Reads agents and listeners.",
                permissions=[
                    UserPermissions.READ_ALL_AGENTS,
                    UserPermissions.READ_ALL_LISTENERS,
                ],
            )
            await create_test_accounts(services=services)

    asyncio.run(seed())

    monkeypatch.setattr(account, "_make_context", make_context)
    return SimpleNamespace(
        data_dir=data_dir,
        db_file=db_file,
        db_url=db_url,
        config_path=config_path,
        contexts=contexts,
        make_context=lambda server_config_path=None: CLIContext(
            server_data_directory=data_dir,
            server_config_path=server_config_path,
        ),
    )


def _invoke_json(capsys, argv: list[str], expected: int = EXIT_OK) -> dict:
    code = run(argv=["account", *argv, "--json"])
    captured = capsys.readouterr()
    assert code == expected, f"stderr={captured.err!r}, stdout={captured.out!r}"
    return json.loads(captured.out)


# --- Checkpoint 2.1: Strict DB opening & CLIContext ---


def test_context_open_database_fails_when_database_null(tmp_path, monkeypatch):
    monkeypatch.delenv("CONSORTIUM_DATABASE_URL", raising=False)
    data_dir = tmp_path / "null-db-data"
    data_dir.mkdir()
    config_path = data_dir / "server_config.json"
    config_path.write_text(json.dumps({"database": None}), encoding="utf-8")

    async def exercise():
        async with CLIContext(
            server_data_directory=data_dir, server_config_path=config_path
        ) as ctx:
            with pytest.raises(PersistentDatabaseUnavailableError):
                await ctx.open_database()
            assert not ctx._database_open
            assert not ctx.get_server_services().database_service.is_started

    asyncio.run(exercise())


def test_context_open_database_respects_env_override_and_disposes(
    tmp_path, monkeypatch
):
    data_dir = tmp_path / "env-db-data"
    data_dir.mkdir()
    db_file = tmp_path / "env.db"
    monkeypatch.setenv(
        "CONSORTIUM_DATABASE_URL", f"sqlite+aiosqlite:///{db_file.as_posix()}"
    )

    async def exercise():
        async with CLIContext(server_data_directory=data_dir) as ctx:
            services = await ctx.open_database()
            assert services.database_service.is_started
            assert db_file.exists()
            roles = await services.authorization_service.get_all_roles()
            assert {role.name for role in roles} == {"ADMIN", "OPERATOR", "SPECTATOR"}
            assert await services.user_accounts_service.get_all_user_accounts() == []
        assert not services.database_service.is_started
        assert not ctx._database_open

    asyncio.run(exercise())


def test_account_cli_fails_loudly_on_null_or_missing_config(
    account_env, tmp_path, capsys
):
    null_cfg = tmp_path / "null_config.json"
    null_cfg.write_text(json.dumps({"database": None}), encoding="utf-8")
    payload = _invoke_json(capsys, ["list", "-s", str(null_cfg)], expected=EXIT_ERROR)
    assert payload["ok"] is False
    assert "No database is configured" in payload["errors"][0]["message"]

    missing_cfg = tmp_path / "does_not_exist.json"
    payload = _invoke_json(
        capsys, ["-s", str(missing_cfg), "list"], expected=EXIT_USAGE
    )
    assert payload["ok"] is False
    assert "does not exist" in payload["errors"][0]["message"]


# --- Checkpoint 2.2: Direct CRUD commands ---


def test_full_crud_lifecycle_and_custom_roles(account_env, capsys):
    # Initial seeded accounts
    listed = _invoke_json(capsys, ["list"])
    assert listed["ok"] is True
    assert [a["username"] for a in listed["result"]] == [
        "admin",
        "operator",
        "spectator",
    ]
    assert all("password" not in a for a in listed["result"])

    # Filter by role
    admins = _invoke_json(capsys, ["list", "--role", "ADMIN"])
    assert [a["username"] for a in admins["result"]] == ["admin"]

    # Create with custom role AUDITOR
    created = _invoke_json(
        capsys,
        ["create", "alice", "--role", "AUDITOR", "--password", "s3cr3t-pass"],
    )
    assert created["ok"] is True
    assert created["result"]["username"] == "alice"
    assert created["result"]["role"] == "AUDITOR"
    assert "password" not in created["result"]
    assert "s3cr3t-pass" not in json.dumps(created)
    alice_id = created["result"]["user_account_id"]

    # Show by username, full UUID, and unambiguous UUID prefix, with --permissions
    for selector in ("alice", alice_id, alice_id[:8]):
        shown = _invoke_json(capsys, ["show", selector, "--permissions"])
        assert shown["ok"] is True
        assert shown["result"]["account"]["username"] == "alice"
        assert shown["result"]["permissions"] == [
            "READ_ALL_AGENTS",
            "READ_ALL_LISTENERS",
        ]
        assert "password" not in shown["result"]["account"]

    # Update username and role
    updated = _invoke_json(
        capsys,
        ["update", alice_id[:8], "--username", "alice2", "--role", "OPERATOR"],
    )
    assert updated["ok"] is True
    assert updated["result"]["account"]["username"] == "alice2"
    assert updated["result"]["account"]["role"] == "OPERATOR"
    assert set(updated["result"]["changed_fields"]) == {"username", "role"}
    assert "password" not in updated["result"]["account"]

    # Change password via passwd
    pw_result = _invoke_json(
        capsys, ["passwd", "alice2", "--password", "new-s3cr3t-pass"]
    )
    assert pw_result["ok"] is True
    assert pw_result["result"]["changed_fields"] == ["password"]
    assert "new-s3cr3t-pass" not in json.dumps(pw_result)

    # Verify password actually persisted in the DB
    async def verify_auth():
        async with account_env.make_context() as ctx:
            svc = (await ctx.open_database()).user_accounts_service
            authed = await svc.authenticate_user_account_credentials(
                username="alice2", password="new-s3cr3t-pass"
            )
            assert authed.username == "alice2"

    asyncio.run(verify_auth())

    # Delete with --yes
    deleted = _invoke_json(capsys, ["delete", "alice2", "--yes"])
    assert deleted["ok"] is True
    assert [s["identifier"] for s in deleted["result"]["successes"]] == ["alice2"]

    # Confirm gone
    missing = _invoke_json(capsys, ["show", "alice2"], expected=EXIT_USAGE)
    assert missing["ok"] is False


def test_text_output_never_leaks_passwords_and_emits_session_note(account_env, capsys):
    secret = "ultra-secret-password-99"
    assert (
        run(
            argv=[
                "account",
                "create",
                "bob",
                "--role",
                "OPERATOR",
                "--password",
                secret,
            ]
        )
        == EXIT_OK
    )
    out = capsys.readouterr()
    assert secret not in out.out and secret not in out.err

    assert run(argv=["account", "list"]) == EXIT_OK
    out = capsys.readouterr()
    assert "bob" in out.out and secret not in out.out

    assert run(argv=["account", "show", "bob", "--permissions"]) == EXIT_OK
    out = capsys.readouterr()
    assert "bob" in out.out and "Permissions:" in out.out and secret not in out.out

    # Username-only update should NOT emit live-session revocation note
    assert run(argv=["account", "update", "bob", "--username", "bobby"]) == EXIT_OK
    out = capsys.readouterr()
    assert "not revoked" not in out.err

    # Role update MUST emit live-session note to stderr
    assert run(argv=["account", "update", "bobby", "--role", "SPECTATOR"]) == EXIT_OK
    out = capsys.readouterr()
    assert "not revoked" in out.err

    # Delete MUST emit live-session note to stderr
    assert run(argv=["account", "delete", "bobby", "--yes"]) == EXIT_OK
    out = capsys.readouterr()
    assert "not revoked" in out.err


def test_bare_password_flag_reads_standard_input(account_env, monkeypatch, capsys):
    # Non-TTY without password flag exits 2 with guidance
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))
    payload = _invoke_json(
        capsys, ["create", "carol", "--role", "OPERATOR"], expected=EXIT_USAGE
    )
    assert "--password" in payload["errors"][0]["message"]

    # A bare --password with nothing on standard input is rejected
    empty = _invoke_json(
        capsys,
        ["create", "carol", "--role", "OPERATOR", "--password"],
        expected=EXIT_USAGE,
    )
    assert empty["errors"][0]["message"] == (
        "The password read from standard input is empty."
    )

    # A bare --password reads the first line cleanly (handles CRLF)
    monkeypatch.setattr(sys, "stdin", io.StringIO("stdin-secret\r\nsecond-line\n"))
    created = _invoke_json(
        capsys, ["create", "carol", "--role", "OPERATOR", "--password"]
    )
    assert created["ok"] is True
    assert "stdin-secret" not in json.dumps(created)

    # passwd with a bare --password
    monkeypatch.setattr(sys, "stdin", io.StringIO("rotated-secret\n"))
    updated = _invoke_json(capsys, ["passwd", "carol", "--password"])
    assert updated["ok"] is True
    assert updated["result"]["changed_fields"] == ["password"]

    async def verify_auth():
        async with account_env.make_context() as ctx:
            svc = (await ctx.open_database()).user_accounts_service
            await svc.authenticate_user_account_credentials(
                username="carol", password="rotated-secret"
            )

    asyncio.run(verify_auth())


def test_errors_duplicates_invalid_roles_ambiguous_prefix_and_dry_run(
    account_env, capsys
):
    # Duplicate username
    dup = _invoke_json(
        capsys,
        ["create", "admin", "--role", "OPERATOR", "--password", "x"],
        expected=EXIT_ERROR,
    )
    assert "already in use" in dup["errors"][0]["message"]

    # Invalid role
    bad_role = _invoke_json(
        capsys,
        ["create", "dave", "--role", "SUPERUSER", "--password", "x"],
        expected=EXIT_USAGE,
    )
    assert bad_role["errors"][0]["message"] == (
        "Unknown role 'SUPERUSER'. Available roles: ADMIN, AUDITOR, OPERATOR, "
        "SPECTATOR."
    )

    # Update with no fields
    no_fields = _invoke_json(capsys, ["update", "admin"], expected=EXIT_USAGE)
    assert "Nothing to update" in no_fields["errors"][0]["message"]

    # Dry run on create does not persist
    dry_create = _invoke_json(
        capsys,
        ["create", "ghost", "--role", "OPERATOR", "--dry-run"],
    )
    assert dry_create["ok"] is True
    assert dry_create["result"]["user_account_id"] is None
    assert _invoke_json(capsys, ["show", "ghost"], expected=EXIT_USAGE)["ok"] is False

    # Ambiguous UUID prefix
    id1 = uuid.UUID("aaaaaaaa-0000-4000-8000-000000000001")
    id2 = uuid.UUID("aaaaaaaa-0000-4000-8000-000000000002")

    async def seed_twins():
        async with account_env.make_context() as ctx:
            database_service = (await ctx.open_database()).database_service
            async with database_service.session_factory.begin() as session:
                spectator_id = await session.scalar(
                    select(RoleDBModel.role_id).where(RoleDBModel.name == "SPECTATOR")
                )
                session.add_all(
                    UserAccountDBModel(
                        user_account_id=user_account_id,
                        username=username,
                        password="pw",
                        role_id=spectator_id,
                    )
                    for user_account_id, username in ((id1, "twin1"), (id2, "twin2"))
                )

    asyncio.run(seed_twins())
    amb = _invoke_json(capsys, ["show", "aaaaaaaa"], expected=EXIT_USAGE)
    assert "ambiguous" in amb["errors"][0]["message"]

    # Dry run on delete does not delete
    dry_del = _invoke_json(capsys, ["delete", "twin1", "--dry-run"])
    assert dry_del["ok"] is True
    assert _invoke_json(capsys, ["show", "twin1"])["ok"] is True

    # Delete unknown account when zero targets resolve exits 2 (usage error)
    missing_del = _invoke_json(
        capsys, ["delete", "nobody", "--yes"], expected=EXIT_USAGE
    )
    assert missing_del["ok"] is False
    assert "nobody" in missing_del["errors"][0]["message"]

    # Partial batch delete (one valid + one missing) deletes valid and exits 1
    partial_del = _invoke_json(
        capsys, ["delete", "twin1", "nobody", "--yes"], expected=EXIT_ERROR
    )
    assert partial_del["ok"] is False
    assert [item["identifier"] for item in partial_del["result"]["successes"]] == [
        "twin1"
    ]
    assert partial_del["errors"][0]["identifier"] == "nobody"


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        (
            ["create", "carol"],
            "A role is required (--role). Available roles: ADMIN, AUDITOR, OPERATOR, "
            "SPECTATOR.",
        ),
        (
            ["create", "carol", "--role", "BOGUS"],
            "Unknown role 'BOGUS'. Available roles: ADMIN, AUDITOR, OPERATOR, "
            "SPECTATOR.",
        ),
        (
            ["create", "--interactive", "--role", "BOGUS"],
            "Unknown role 'BOGUS'. Available roles: ADMIN, AUDITOR, OPERATOR, "
            "SPECTATOR.",
        ),
    ],
)
def test_create_checks_the_role_before_prompting(
    account_env, monkeypatch, capsys, argv, message
):
    read_password = Mock()
    read_text = Mock()
    monkeypatch.setattr(widgets, "prompt_password", read_password)
    monkeypatch.setattr(widgets, "prompt_text", read_text)
    monkeypatch.setattr(widgets, "is_interactive_tty", lambda: True)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True, raising=False)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True, raising=False)

    res = _invoke_json(capsys, argv, expected=EXIT_USAGE)

    assert res["errors"][0]["message"] == message
    read_password.assert_not_called()
    read_text.assert_not_called()


def _delete_every_account_and_role(account_env) -> None:
    async def delete_all():
        async with account_env.make_context(account_env.config_path) as ctx:
            services = await ctx.open_database()
            async with services.database_service.session_factory.begin() as session:
                await session.execute(delete(UserAccountDBModel))
                await session.execute(delete(RoleDBModel))

    asyncio.run(delete_all())


def test_choosing_a_role_when_none_exist_fails_with_a_hint(
    account_env, monkeypatch, capsys
):
    _delete_every_account_and_role(account_env=account_env)
    read_text = Mock()
    monkeypatch.setattr(widgets, "prompt_text", read_text)
    monkeypatch.setattr(widgets, "is_interactive_tty", lambda: True)

    res = _invoke_json(capsys, ["create", "--interactive"], expected=EXIT_USAGE)
    assert res["errors"][0]["message"] == role_operations.NO_ROLES_MESSAGE
    read_text.assert_not_called()

    with pytest.raises(CLIUsageError, match="No roles exist"):
        account_browser._choose_role(
            context_factory=lambda: account_env.make_context(account_env.config_path)
        )


def test_text_output_shows_markup_characters_literally(account_env, capsys):
    _invoke_json(capsys, ["create", "x[/]y", "--role", "AUDITOR", "--password", "pw"])
    assert run(argv=["account", "list"]) == EXIT_OK
    assert "x[/]y" in capsys.readouterr().out


def test_demoting_the_only_admin_needs_no_confirmation(account_env, capsys):
    res = _invoke_json(capsys, ["update", "admin", "--role", "OPERATOR"])
    assert res["result"]["account"]["role"] == "OPERATOR"


def test_deleting_every_account_warns_that_none_remain(account_env, capsys):
    usernames = [
        entry["username"] for entry in _invoke_json(capsys, ["list"])["result"]
    ]

    code = run(argv=["account", "delete", *usernames, "--dry-run", "--json"])
    captured = capsys.readouterr()
    assert code == EXIT_OK
    assert json.loads(captured.out)["result"]["no_accounts_remain"] is True
    assert "would leave no user accounts" in captured.err

    code = run(argv=["account", "delete", *usernames[1:], "--yes", "--json"])
    captured = capsys.readouterr()
    assert code == EXIT_OK
    assert json.loads(captured.out)["result"]["no_accounts_remain"] is False
    assert "No user accounts remain" not in captured.err

    code = run(argv=["account", "delete", usernames[0], "--yes", "--json"])
    captured = capsys.readouterr()
    assert code == EXIT_OK
    assert json.loads(captured.out)["result"]["no_accounts_remain"] is True
    assert "No user accounts remain" in captured.err


def test_server_config_flag_before_and_after_subcommand(account_env, capsys):
    cfg = str(account_env.config_path)
    before = _invoke_json(capsys, ["-s", cfg, "list"])
    after = _invoke_json(capsys, ["list", "-s", cfg])
    assert before["result"] == after["result"]


def test_create_interactive_wizard(account_env, monkeypatch, capsys):
    monkeypatch.setattr(widgets, "is_interactive_tty", lambda: False)
    res = _invoke_json(capsys, ["create", "--interactive"], expected=EXIT_USAGE)
    assert res["ok"] is False

    monkeypatch.setattr(widgets, "is_interactive_tty", lambda: True)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True, raising=False)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True, raising=False)
    monkeypatch.setattr(widgets, "prompt_text", Mock(return_value="eve"))
    monkeypatch.setattr(widgets, "select_one", Mock(return_value="AUDITOR"))
    monkeypatch.setattr(widgets, "prompt_password", Mock(return_value="eve-secret"))
    res = _invoke_json(capsys, ["create", "--interactive"])
    assert res["ok"] is True
    assert res["result"]["username"] == "eve"
    assert res["result"]["role"] == "AUDITOR"
    assert "eve-secret" not in json.dumps(res)


# --- Checkpoint 2.3: Interactive account browser ---


@pytest.mark.parametrize("argv", [["account"], ["account", "browse"]])
def test_account_browser_non_tty_exits_usage(account_env, monkeypatch, capsys, argv):
    monkeypatch.setattr(widgets, "is_interactive_tty", lambda: False)
    assert run(argv=argv) == EXIT_USAGE
    assert "consortium account list" in capsys.readouterr().err


def test_account_browser_refresh_details_actions_and_no_open_db_across_prompts(
    account_env, monkeypatch, capsys
):
    monkeypatch.setattr(widgets, "is_interactive_tty", lambda: True)
    created_contexts: list[CLIContext] = []

    def context_factory() -> CLIContext:
        ctx = account_env.make_context()
        created_contexts.append(ctx)
        return ctx

    def assert_no_db_open():
        for ctx in created_contexts:
            assert not ctx._database_open
            if ctx._server_services is not None:
                assert not ctx._server_services.database_service.is_started

    events = [
        # 1. Refresh after external create -> sees new account
        "refresh",
        # 2. Open details of external account
        "open_ext",
        # 3. Create account via actions menu
        "create",
        # 4. Change password of created account via actions menu
        "passwd",
        # 5. Delete created account via actions menu
        "delete",
        # 6. Exit
        "back",
    ]
    step = 0

    def fake_browser(message, items, state):
        nonlocal step
        assert_no_db_open()
        current = events[step]
        step += 1
        if current == "refresh":
            state.search = ""

            # Externally insert an account while browser is idle
            async def external_create():
                async with account_env.make_context() as ctx:
                    await accounts.create_account(
                        context=ctx,
                        username="ext_user",
                        password="ext-password",
                        role="AUDITOR",
                    )

            asyncio.run(external_create())
            return "refresh", None
        if current == "open_ext":
            ext = next(item for item in items if item.label.startswith("ext_user"))
            return "open", ext.id
        if current == "create":
            return "actions", items[0].id
        if current == "passwd":
            target = next(item for item in items if item.label.startswith("browser_u"))
            return "actions", target.id
        if current == "delete":
            target = next(item for item in items if item.label.startswith("browser_u"))
            return "actions", target.id
        return "back", None

    select_answers = iter(["back", "create", "OPERATOR", "password", "delete"])

    def fake_select_one(message, options):
        assert_no_db_open()
        return next(select_answers)

    def fake_prompt_text(message, default="", validator=None):
        assert_no_db_open()
        return "browser_u"

    passwords = iter(["browser-secret-1", "browser-secret-2"])

    def fake_prompt_password(message, confirm_password=False):
        assert_no_db_open()
        return next(passwords)

    def fake_confirm(message, default=True, danger=False):
        assert_no_db_open()
        return True

    monkeypatch.setattr(widgets, "run_list_browser", fake_browser)
    monkeypatch.setattr(widgets, "select_one", fake_select_one)
    monkeypatch.setattr(widgets, "prompt_text", fake_prompt_text)
    monkeypatch.setattr(widgets, "prompt_password", fake_prompt_password)
    monkeypatch.setattr(widgets, "confirm", fake_confirm)

    assert (
        account_browser.run_account_browser(
            context_factory=context_factory, server_config=None
        )
        == EXIT_OK
    )
    assert_no_db_open()
    captured = capsys.readouterr()
    assert "ext_user" in captured.out
    assert "READ_ALL_AGENTS" in captured.out
    assert "Tip: consortium account show ext_user --permissions" in captured.out
    assert (
        "Tip: consortium account create browser_u --role OPERATOR --password"
        in captured.out
    )
    assert "Tip: consortium account passwd browser_u --password" in captured.out
    assert "Tip: consortium account delete browser_u --yes" in captured.out
    assert "browser-secret-1" not in captured.out
    assert "browser-secret-2" not in captured.out
    assert "ext-password" not in captured.out


def test_account_whitespace_and_short_prefix(account_env, capsys):
    # Whitespace-only usernames are rejected on create and update
    res = _invoke_json(
        capsys,
        ["create", "   ", "--role", "OPERATOR", "--password", "pw"],
        expected=EXIT_USAGE,
    )
    assert res["ok"] is False
    res = _invoke_json(
        capsys,
        ["update", "admin", "--username", "   "],
        expected=EXIT_USAGE,
    )
    assert res["ok"] is False

    # 3-char hex prefix explains minimum 4-character requirement
    admin_id = _invoke_json(capsys, ["show", "admin"])["result"]["account"][
        "user_account_id"
    ]
    short_res = _invoke_json(capsys, ["show", admin_id[:3]], expected=EXIT_USAGE)
    assert "at least 4 characters" in short_res["errors"][0]["message"]


def test_account_browser_rename_tip_includes_old_username_and_server_config(
    account_env, monkeypatch, capsys
):
    monkeypatch.setattr(widgets, "is_interactive_tty", lambda: True)
    _invoke_json(capsys, ["create", "bob", "--password", "pw", "--role", "OPERATOR"])
    bob_id = _invoke_json(capsys, ["show", "bob"])["result"]["account"][
        "user_account_id"
    ]
    monkeypatch.setattr(widgets, "prompt_text", Mock(return_value="bobby"))
    account_browser._update(
        context_factory=account_env.make_context,
        account_id=bob_id,
        field="username",
        server_config="custom_server.json",
    )
    output = capsys.readouterr().out
    assert (
        "Tip: consortium account update bob --username bobby -s custom_server.json"
        in output
    )


def test_bare_password_flag_prompts_in_a_terminal(account_env, monkeypatch, capsys):
    prompt = Mock(return_value="typed-secret")
    monkeypatch.setattr(widgets, "prompt_password", prompt)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True, raising=False)

    updated = _invoke_json(capsys, ["update", "operator", "--password"])

    assert updated["result"]["changed_fields"] == ["password"]
    prompt.assert_called_once_with(message="Password", confirm_password=True)
