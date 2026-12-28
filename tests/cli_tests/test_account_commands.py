import asyncio
import io
import json
import sys
import uuid
from unittest.mock import Mock

import pytest
from sqlalchemy import select

from consortium.api.models.enums import UserPermissions
from consortium.cli.context import CLIContext
from consortium.cli.main import run
from consortium.cli.output import EXIT_ERROR, EXIT_OK, EXIT_USAGE
from consortium.cli.ui import widgets
from consortium.server.database.database_models import RoleDBModel, UserAccountDBModel
from tests.cli_tests.conftest import write_server_config
from tests.database_helpers import create_test_accounts


def _with_services(operation):
    """Runs `operation` on the services of a context opened outside any command."""

    async def main():
        async with CLIContext() as context:
            return await operation(await context.open_database())

    return asyncio.run(main())


@pytest.fixture
def account_env(server_data_directory):
    """The default server config names a SQLite file with test accounts and AUDITOR.

    Returns the config file's path, for the tests that pass it with `-s`.
    """
    config = server_data_directory / "server_config.yaml"
    write_server_config(config, server_data_directory.parent / "consortium.db")

    async def seed(services):
        await services.authorization.create_role(
            name="AUDITOR",
            description="Reads agents and listeners.",
            permissions=[
                UserPermissions.READ_ALL_AGENTS,
                UserPermissions.READ_ALL_LISTENERS,
            ],
        )
        await create_test_accounts(services=services)

    _with_services(seed)
    return config


def _invoke_json(capsys, argv: list[str], expected: int = EXIT_OK) -> dict:
    code = run(argv=["account", *argv, "--json"])
    captured = capsys.readouterr()
    assert code == expected, f"stderr={captured.err!r}, stdout={captured.out!r}"
    return json.loads(captured.out)


def _authenticates(username: str, password: str) -> bool:
    async def authenticate(services):
        await services.user_accounts.authenticate(username=username, password=password)

    _with_services(authenticate)
    return True


def _interactive_terminal(monkeypatch) -> None:
    monkeypatch.setattr(widgets, "is_interactive_tty", lambda: True)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True, raising=False)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True, raising=False)


# --- Direct commands ---


@pytest.mark.usefixtures("account_env")
def test_full_crud_lifecycle_and_custom_roles(capsys):
    listed = _invoke_json(capsys, ["list"])["result"]
    assert [a["username"] for a in listed] == ["admin", "operator", "spectator"]
    assert all("password" not in a for a in listed)

    admins = _invoke_json(capsys, ["list", "--role", "ADMIN"])["result"]
    assert [a["username"] for a in admins] == ["admin"]

    created = _invoke_json(
        capsys,
        ["create", "alice", "--role", "AUDITOR", "--password", "s3cr3t-pass"],
    )
    assert created["result"]["username"] == "alice"
    assert created["result"]["role"] == "AUDITOR"
    assert "s3cr3t-pass" not in json.dumps(created)
    alice_id = created["result"]["user_account_id"]

    # By username, full UUID and unambiguous UUID prefix.
    for selector in ("alice", alice_id, alice_id[:8]):
        shown = _invoke_json(capsys, ["show", selector, "--permissions"])["result"]
        assert shown["account"]["username"] == "alice"
        assert shown["permissions"] == ["READ_ALL_AGENTS", "READ_ALL_LISTENERS"]
        assert "password" not in shown["account"]

    updated = _invoke_json(
        capsys,
        ["update", alice_id[:8], "--username", "alice2", "--role", "OPERATOR"],
    )["result"]
    assert updated["account"]["username"] == "alice2"
    assert updated["account"]["role"] == "OPERATOR"
    assert set(updated["changed_fields"]) == {"username", "role"}

    changed = _invoke_json(
        capsys, ["passwd", "alice2", "--password", "new-s3cr3t-pass"]
    )
    assert changed["result"]["changed_fields"] == ["password"]
    assert "new-s3cr3t-pass" not in json.dumps(changed)
    assert _authenticates(username="alice2", password="new-s3cr3t-pass")

    deleted = _invoke_json(capsys, ["delete", "alice2", "--yes"])["result"]
    assert [s["identifier"] for s in deleted["successes"]] == ["alice2"]
    _invoke_json(capsys, ["show", "alice2"], expected=EXIT_USAGE)


@pytest.mark.usefixtures("account_env")
def test_text_output_never_leaks_passwords_and_notes_live_sessions(capsys):
    secret = "ultra-secret-password-99"
    argv = ["account", "create", "bob", "--role", "OPERATOR", "--password", secret]
    assert run(argv=argv) == EXIT_OK
    assert run(argv=["account", "list"]) == EXIT_OK
    assert run(argv=["account", "show", "bob", "--permissions"]) == EXIT_OK
    out = capsys.readouterr()
    assert "bob" in out.out
    assert secret not in out.out + out.err

    # Sessions keep their permissions until they expire, so only changes to an
    # account's role or existence mention them.
    assert run(argv=["account", "update", "bob", "--username", "bobby"]) == EXIT_OK
    assert "session" not in capsys.readouterr().err
    assert run(argv=["account", "update", "bobby", "--role", "SPECTATOR"]) == EXIT_OK
    assert "session" in capsys.readouterr().err
    assert run(argv=["account", "delete", "bobby", "--yes"]) == EXIT_OK
    assert "session" in capsys.readouterr().err


@pytest.mark.usefixtures("account_env")
def test_bare_password_flag_reads_standard_input(monkeypatch, capsys):
    # With no password option and no terminal to prompt in, the error names the option.
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))
    payload = _invoke_json(
        capsys, ["create", "carol", "--role", "OPERATOR"], expected=EXIT_USAGE
    )
    assert "--password" in payload["errors"][0]["message"]

    _invoke_json(
        capsys,
        ["create", "carol", "--role", "OPERATOR", "--password"],
        expected=EXIT_USAGE,
    )

    # Only the first line is read, without its CRLF.
    monkeypatch.setattr(sys, "stdin", io.StringIO("stdin-secret\r\nsecond-line\n"))
    created = _invoke_json(
        capsys, ["create", "carol", "--role", "OPERATOR", "--password"]
    )
    assert "stdin-secret" not in json.dumps(created)
    assert _authenticates(username="carol", password="stdin-secret")

    monkeypatch.setattr(sys, "stdin", io.StringIO("rotated-secret\n"))
    updated = _invoke_json(capsys, ["passwd", "carol", "--password"])
    assert updated["result"]["changed_fields"] == ["password"]
    assert _authenticates(username="carol", password="rotated-secret")


@pytest.mark.usefixtures("account_env")
def test_bare_password_flag_prompts_in_a_terminal(monkeypatch, capsys):
    prompt = Mock(return_value="typed-secret")
    monkeypatch.setattr(widgets, "prompt_password", prompt)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True, raising=False)

    updated = _invoke_json(capsys, ["update", "operator", "--password"])

    assert updated["result"]["changed_fields"] == ["password"]
    prompt.assert_called_once_with(message="Password", confirm_password=True)
    assert _authenticates(username="operator", password="typed-secret")


@pytest.mark.usefixtures("account_env")
@pytest.mark.parametrize(
    ("argv", "expected", "mentions"),
    [
        (
            ["create", "admin", "--role", "OPERATOR", "--password", "x"],
            EXIT_ERROR,
            "admin",
        ),
        (
            ["create", "dave", "--role", "SUPERUSER", "--password", "x"],
            EXIT_USAGE,
            "SUPERUSER",
        ),
        (["create", "   ", "--role", "OPERATOR", "--password", "x"], EXIT_USAGE, None),
        (["create", " x", "--role", "OPERATOR", "--dry-run"], EXIT_USAGE, "username"),
        (
            ["create", "dave", "--role", "OPERATOR", "--password", "x" * 1025],
            EXIT_USAGE,
            "too long",
        ),
        (["update", "admin", "--password", "x" * 1025], EXIT_USAGE, "too long"),
        (["update", "admin"], EXIT_USAGE, None),
        (["update", "admin", "--username", "   "], EXIT_USAGE, None),
        (["update", "admin", "--role", "SUPERUSER"], EXIT_USAGE, "SUPERUSER"),
        (["show", "nobody"], EXIT_USAGE, "nobody"),
        (["delete", "nobody", "--yes"], EXIT_USAGE, "nobody"),
    ],
)
def test_invalid_requests_are_rejected(capsys, argv, expected, mentions):
    before = _invoke_json(capsys, ["list"])["result"]
    payload = _invoke_json(capsys, argv, expected=expected)
    assert payload["ok"] is False
    if mentions is not None:
        assert mentions in payload["errors"][0]["message"]
    assert _invoke_json(capsys, ["list"])["result"] == before


@pytest.mark.usefixtures("account_env")
def test_dry_runs_change_nothing(capsys):
    dry_create = _invoke_json(
        capsys, ["create", "ghost", "--role", "OPERATOR", "--dry-run"]
    )
    assert dry_create["result"]["user_account_id"] is None
    _invoke_json(capsys, ["show", "ghost"], expected=EXIT_USAGE)

    _invoke_json(capsys, ["delete", "operator", "--dry-run"])
    _invoke_json(capsys, ["show", "operator"])

    _invoke_json(capsys, ["passwd", "operator", "--password", "current-pass"])
    for password, changed_fields in (
        ("current-pass", []),
        ("another-pass", ["password"]),
    ):
        dry_update = _invoke_json(
            capsys, ["update", "operator", "--password", password, "--dry-run"]
        )
        assert dry_update["result"]["changed_fields"] == changed_fields
    assert _authenticates(username="operator", password="current-pass")


@pytest.mark.usefixtures("account_env")
def test_uuid_prefixes_must_be_long_enough_and_unambiguous(capsys):
    # Accounts get random UUIDs, so two sharing a prefix are inserted directly.
    twin_ids = [
        uuid.UUID("aaaaaaaa-0000-4000-8000-000000000001"),
        uuid.UUID("aaaaaaaa-0000-4000-8000-000000000002"),
    ]

    async def insert_twins(services):
        async with services.database.session_factory.begin() as session:
            role_id = await session.scalar(
                select(RoleDBModel.role_id).where(RoleDBModel.name == "SPECTATOR")
            )
            session.add_all(
                UserAccountDBModel(
                    user_account_id=user_account_id,
                    username=f"twin{index}",
                    password_hash="pw",
                    role_id=role_id,
                )
                for index, user_account_id in enumerate(twin_ids)
            )

    _with_services(insert_twins)
    ambiguous = _invoke_json(capsys, ["show", "aaaaaaaa"], expected=EXIT_USAGE)
    assert "twin0" in ambiguous["errors"][0]["message"]
    assert "twin1" in ambiguous["errors"][0]["message"]
    assert (
        _invoke_json(capsys, ["show", "aaaaaaaa-0000-4000-8000-000000000002"])[
            "result"
        ]["account"]["username"]
        == "twin1"
    )
    _invoke_json(capsys, ["show", "aaa"], expected=EXIT_USAGE)


@pytest.mark.usefixtures("account_env")
def test_partial_batch_delete_deletes_what_it_can(capsys):
    partial = _invoke_json(
        capsys, ["delete", "operator", "nobody", "--yes"], expected=EXIT_ERROR
    )
    assert [item["identifier"] for item in partial["result"]["successes"]] == [
        "operator"
    ]
    assert partial["errors"][0]["identifier"] == "nobody"
    _invoke_json(capsys, ["show", "operator"], expected=EXIT_USAGE)


@pytest.mark.usefixtures("account_env")
@pytest.mark.parametrize(
    ("argv", "mentions"),
    [
        (["create", "carol"], "--role"),
        (["create", "carol", "--role", "BOGUS"], "BOGUS"),
        (["create", "--interactive", "--role", "BOGUS"], "BOGUS"),
    ],
)
def test_create_checks_the_role_before_prompting(monkeypatch, capsys, argv, mentions):
    read_password = Mock()
    read_text = Mock()
    monkeypatch.setattr(widgets, "prompt_password", read_password)
    monkeypatch.setattr(widgets, "prompt_text", read_text)
    _interactive_terminal(monkeypatch)

    payload = _invoke_json(capsys, argv, expected=EXIT_USAGE)

    message = payload["errors"][0]["message"]
    assert mentions in message
    # The available roles are listed.
    assert all(role in message for role in ("ADMIN", "AUDITOR", "OPERATOR"))
    read_password.assert_not_called()
    read_text.assert_not_called()


@pytest.mark.usefixtures("account_env")
def test_create_interactive_wizard(monkeypatch, capsys):
    monkeypatch.setattr(widgets, "is_interactive_tty", lambda: False)
    _invoke_json(capsys, ["create", "--interactive"], expected=EXIT_USAGE)

    _interactive_terminal(monkeypatch)
    monkeypatch.setattr(widgets, "prompt_text", Mock(return_value="eve"))
    monkeypatch.setattr(widgets, "select_one", Mock(return_value="AUDITOR"))
    monkeypatch.setattr(widgets, "prompt_password", Mock(return_value="eve-secret"))
    created = _invoke_json(capsys, ["create", "--interactive"])
    assert created["result"]["username"] == "eve"
    assert created["result"]["role"] == "AUDITOR"
    assert "eve-secret" not in json.dumps(created)
    assert _authenticates(username="eve", password="eve-secret")


@pytest.mark.usefixtures("account_env")
def test_text_output_shows_markup_characters_literally(capsys):
    _invoke_json(capsys, ["create", "x[/]y", "--role", "AUDITOR", "--password", "pw"])
    assert run(argv=["account", "list"]) == EXIT_OK
    assert "x[/]y" in capsys.readouterr().out


@pytest.mark.usefixtures("account_env")
def test_demoting_the_only_admin_needs_no_confirmation(capsys):
    updated = _invoke_json(capsys, ["update", "admin", "--role", "OPERATOR"])
    assert updated["result"]["account"]["role"] == "OPERATOR"


@pytest.mark.usefixtures("account_env")
def test_deleting_every_account_warns_that_none_remain(capsys):
    usernames = [
        entry["username"] for entry in _invoke_json(capsys, ["list"])["result"]
    ]

    def delete(*flags: str) -> tuple[bool, str]:
        assert run(argv=["account", "delete", *flags, "--json"]) == EXIT_OK
        captured = capsys.readouterr()
        warned = "no user accounts" in captured.err.lower()
        return json.loads(captured.out)["result"]["no_accounts_remain"], warned

    remain_none, warning = delete(*usernames, "--dry-run")
    assert remain_none is True and warning

    remain_none, warning = delete(*usernames[1:], "--yes")
    assert remain_none is False and not warning

    remain_none, warning = delete(usernames[0], "--yes")
    assert remain_none is True and warning


def test_server_config_flag_before_and_after_subcommand(account_env, capsys):
    before = _invoke_json(capsys, ["-s", str(account_env), "list"])
    after = _invoke_json(capsys, ["list", "-s", str(account_env)])
    assert before["result"] == after["result"]


# --- Interactive account browser ---


@pytest.mark.parametrize("argv", [["account"], ["account", "browse"]])
def test_account_browser_needs_a_terminal(account_env, monkeypatch, capsys, argv):
    monkeypatch.setattr(widgets, "is_interactive_tty", lambda: False)
    assert run(argv=argv) == EXIT_USAGE
    assert "consortium account list" in capsys.readouterr().err


class _Script:
    """Answers the browser's widgets in order, recording each widget asked."""

    def __init__(self, monkeypatch, answers, between_prompts=lambda: None):
        self.answers = iter(answers)
        self.asked: list[str] = []
        self.items = []
        for name in (
            "run_list_browser",
            "select_one",
            "prompt_text",
            "prompt_password",
            "confirm",
        ):
            monkeypatch.setattr(widgets, name, self._answerer(name, between_prompts))

    def _answerer(self, name, between_prompts):
        def answer(*_args, **kwargs):
            between_prompts()
            if name == "run_list_browser":
                self.items = kwargs["items"]
            expected, value = next(self.answers)
            assert expected == name, (expected, name)
            self.asked.append(name)
            return value(self) if callable(value) else value

        return answer

    def item_id(self, label_prefix: str) -> str:
        return next(
            item.id for item in self.items if item.label.startswith(label_prefix)
        )


def test_account_browser_manages_accounts_and_closes_the_database_between_prompts(
    account_env, monkeypatch, capsys
):
    _interactive_terminal(monkeypatch)
    opened = []

    class RecordingContext(CLIContext):
        async def open_database(self):
            services = await super().open_database()
            opened.append(services)
            return services

    # The account command builds its contexts from this name in the context module.
    monkeypatch.setattr("consortium.cli.commands.account.CLIContext", RecordingContext)

    def no_database_open():
        assert not any(s.database.is_started for s in opened)

    def create_externally(script):
        argv = ["account", "create", "ext_user", "--role", "AUDITOR"]
        assert run(argv=[*argv, "--password", "ext-password", "--json"]) == EXIT_OK
        return "refresh", None

    script = _Script(
        monkeypatch,
        [
            # Rows are re-read on refresh, so an account created meanwhile appears.
            ("run_list_browser", create_externally),
            ("run_list_browser", lambda s: ("open", s.item_id("ext_user"))),
            ("select_one", "back"),
            ("run_list_browser", lambda s: ("actions", None)),
            ("select_one", "create"),
            ("prompt_text", "browser_u"),
            ("select_one", "OPERATOR"),
            ("prompt_password", "browser-secret-1"),
            ("run_list_browser", lambda s: ("actions", s.item_id("browser_u"))),
            ("select_one", "username"),
            ("prompt_text", "browser_v"),
            ("run_list_browser", lambda s: ("actions", s.item_id("browser_v"))),
            ("select_one", "password"),
            ("prompt_password", "browser-secret-2"),
            ("run_list_browser", lambda s: ("open", s.item_id("browser_v"))),
            ("select_one", "back"),
            ("run_list_browser", lambda s: ("actions", s.item_id("browser_v"))),
            ("select_one", "delete"),
            ("confirm", True),
            ("run_list_browser", lambda s: ("back", None)),
        ],
        between_prompts=no_database_open,
    )

    assert run(argv=["account", "-s", str(account_env), "browse"]) == EXIT_OK
    no_database_open()
    assert opened

    out = capsys.readouterr().out
    assert "ext_user" in out
    assert "READ_ALL_AGENTS" in out
    for secret in ("browser-secret-1", "browser-secret-2", "ext-password"):
        assert secret not in out
    # Each change shows the direct command that does the same; a rename names the
    # account by its old username, and every command keeps the -s option.
    for command in (
        "consortium account create browser_u",
        "consortium account update browser_u --username browser_v",
        "consortium account passwd browser_v",
        "consortium account delete browser_v",
    ):
        line = next(line for line in out.splitlines() if command in line)
        assert str(account_env) in line
    _invoke_json(capsys, ["show", "browser_v"], expected=EXIT_USAGE)
    assert len(script.asked) == 20


def test_account_browser_reports_that_no_roles_exist(account_env, monkeypatch, capsys):
    usernames = [
        entry["username"] for entry in _invoke_json(capsys, ["list"])["result"]
    ]
    _invoke_json(capsys, ["delete", *usernames, "--yes"])
    for role in ("ADMIN", "AUDITOR", "OPERATOR", "SPECTATOR"):
        assert run(argv=["role", "delete", role, "--yes", "--json"]) == EXIT_OK
    capsys.readouterr()

    _interactive_terminal(monkeypatch)
    _invoke_json(capsys, ["create", "--interactive"], expected=EXIT_USAGE)

    _Script(
        monkeypatch,
        [
            ("run_list_browser", lambda s: ("actions", None)),
            ("select_one", "create"),
            ("prompt_text", "nobody"),
            # No role or password prompt: the error is shown and the browser goes on.
            ("run_list_browser", lambda s: ("back", None)),
        ],
    )
    assert run(argv=["account", "browse"]) == EXIT_OK
    assert "consortium role create" in capsys.readouterr().err
