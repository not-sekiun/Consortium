import asyncio
import json
from unittest.mock import Mock

import pytest

from consortium.api.models.enums import UserPermissions
from consortium.cli.context import CLIContext
from consortium.cli.main import run
from consortium.cli.output import EXIT_OK, EXIT_USAGE
from tests.cli_tests.conftest import write_server_config
from tests.database_helpers import create_test_accounts


@pytest.fixture
def role_env(server_data_directory):
    """The default server configuration names a SQLite file holding test accounts."""
    write_server_config(
        server_data_directory / "server_config.yaml",
        server_data_directory.parent / "consortium.db",
    )

    async def seed():
        async with CLIContext() as context:
            await create_test_accounts(services=await context.open_database())

    asyncio.run(seed())


def _invoke_json(capsys, argv: list[str], expected: int = EXIT_OK) -> dict:
    code = run(argv=["role", *argv, "--json"])
    captured = capsys.readouterr()
    assert code == expected, f"stderr={captured.err!r}, stdout={captured.out!r}"
    return json.loads(captured.out)


def _role_names(capsys) -> list[str]:
    return [entry["name"] for entry in _invoke_json(capsys, ["list"])["result"]]


@pytest.mark.usefixtures("role_env")
def test_list_and_show_by_name_or_id(capsys):
    listed = _invoke_json(capsys, ["list"])["result"]
    assert [entry["name"] for entry in listed] == ["ADMIN", "OPERATOR", "SPECTATOR"]

    spectator = next(entry for entry in listed if entry["name"] == "SPECTATOR")
    assert _invoke_json(capsys, ["show", "SPECTATOR"])["result"] == spectator
    assert _invoke_json(capsys, ["show", spectator["role_id"]])["result"] == spectator

    missing = _invoke_json(capsys, ["show", "ROOT"], expected=EXIT_USAGE)
    assert "ROOT" in missing["errors"][0]["message"]


@pytest.mark.usefixtures("role_env")
def test_create_role(capsys):
    argv = [
        "create",
        "AUDITOR",
        "--description",
        "Reads agents.",
        "--permission",
        "READ_ALL_LISTENERS",
        "--permission",
        "READ_ALL_AGENTS",
    ]
    preview = _invoke_json(capsys, [*argv, "--dry-run"])["result"]
    assert preview["role_id"] is None
    assert "AUDITOR" not in _role_names(capsys)

    created = _invoke_json(capsys, argv)["result"]
    assert created["description"] == "Reads agents."
    assert created["permissions"] == ["READ_ALL_AGENTS", "READ_ALL_LISTENERS"]
    assert _invoke_json(capsys, ["show", "AUDITOR"])["result"] == created


@pytest.mark.usefixtures("role_env")
@pytest.mark.parametrize("dry_run", [False, True])
def test_create_role_rejects_bad_names_and_permissions(capsys, dry_run):
    flags = ["--dry-run"] if dry_run else []
    duplicate = _invoke_json(capsys, ["create", "ADMIN", *flags], expected=EXIT_USAGE)
    assert "ADMIN" in duplicate["errors"][0]["message"]
    for blank in ("", "   "):
        _invoke_json(capsys, ["create", blank, *flags], expected=EXIT_USAGE)

    unknown = _invoke_json(
        capsys,
        ["create", "AUDITOR", "--permission", "FLY", *flags],
        expected=EXIT_USAGE,
    )
    # The error names the bad permission and lists the ones that exist.
    message = unknown["errors"][0]["message"]
    assert "FLY" in message
    assert all(permission in message for permission in UserPermissions)
    assert "AUDITOR" not in _role_names(capsys)


@pytest.mark.usefixtures("role_env")
def test_groups_are_saved_as_their_permissions_and_all_as_it_is(capsys):
    argv = ["create", "AUDITOR", "--permission", "server:read"]
    expanded = ["READ_SERVER_CONFIG", "READ_SERVER_RELEASE"]
    preview = _invoke_json(capsys, [*argv, "--dry-run"])["result"]
    assert preview["permissions"] == expanded
    _invoke_json(capsys, argv)
    shown = _invoke_json(capsys, ["show", "AUDITOR"])["result"]
    assert shown["permissions"] == expanded

    _invoke_json(capsys, ["update", "AUDITOR", "--permission", "ALL"])
    shown = _invoke_json(capsys, ["show", "AUDITOR"])["result"]
    assert shown["permissions"] == ["ALL"]


@pytest.mark.usefixtures("role_env")
def test_update_role(capsys):
    _invoke_json(capsys, ["create", "AUDITOR", "--permission", "READ_ALL_AGENTS"])

    preview = _invoke_json(
        capsys, ["update", "AUDITOR", "--name", "AUDIT", "--dry-run"]
    )["result"]
    assert preview["changed_fields"] == ["name"]
    assert preview["role"]["name"] == "AUDIT"
    assert preview["role"]["permissions"] == ["READ_ALL_AGENTS"]
    assert "AUDITOR" in _role_names(capsys)

    _invoke_json(capsys, ["update", "AUDITOR"], expected=EXIT_USAGE)

    updated = _invoke_json(
        capsys,
        [
            "update",
            "AUDITOR",
            "--name",
            "AUDIT",
            "--description",
            "Audits.",
            "--permission",
            "READ_ALL_LISTENERS",
        ],
    )["result"]
    assert updated["changed_fields"] == ["name", "description", "permissions"]
    assert updated["role"]["permissions"] == ["READ_ALL_LISTENERS"]
    assert _invoke_json(capsys, ["show", "AUDIT"])["result"] == updated["role"]

    unchanged = _invoke_json(
        capsys, ["update", "AUDIT", "--permission", "READ_ALL_LISTENERS"]
    )["result"]
    assert unchanged["changed_fields"] == []

    taken = _invoke_json(
        capsys, ["update", "AUDIT", "--name", "OPERATOR"], expected=EXIT_USAGE
    )
    assert "OPERATOR" in taken["errors"][0]["message"]


@pytest.mark.usefixtures("role_env")
def test_delete_role(capsys, monkeypatch):
    _invoke_json(capsys, ["create", "AUDITOR"])

    # Without --yes a non-interactive delete must not proceed.
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    unconfirmed = _invoke_json(capsys, ["delete", "AUDITOR"], expected=EXIT_USAGE)
    assert "--yes" in unconfirmed["errors"][0]["message"]

    _invoke_json(capsys, ["delete", "AUDITOR", "--dry-run"])
    assert "AUDITOR" in _role_names(capsys)

    deleted = _invoke_json(capsys, ["delete", "AUDITOR", "--yes"])["result"]
    assert deleted["name"] == "AUDITOR"
    assert "AUDITOR" not in _role_names(capsys)


@pytest.mark.usefixtures("role_env")
@pytest.mark.parametrize("dry_run", [False, True])
def test_delete_role_held_by_accounts_names_them(capsys, dry_run):
    flags = ["--dry-run"] if dry_run else ["--yes"]
    held = _invoke_json(capsys, ["delete", "OPERATOR", *flags], expected=EXIT_USAGE)
    assert "operator" in held["errors"][0]["message"]
    assert "OPERATOR" in _role_names(capsys)


@pytest.mark.usefixtures("role_env")
def test_text_output_notes_that_a_running_server_needs_a_restart(capsys):
    assert run(argv=["role", "create", "AUDITOR", "--dry-run"]) == EXIT_OK
    captured = capsys.readouterr()
    assert "AUDITOR" in captured.out
    assert "restart" not in captured.out + captured.err

    assert run(argv=["role", "create", "AUDITOR"]) == EXIT_OK
    captured = capsys.readouterr()
    assert "AUDITOR" in captured.out
    assert "restart" in captured.out + captured.err

    assert run(argv=["role", "list"]) == EXIT_OK
    assert "AUDITOR" in capsys.readouterr().out


@pytest.mark.usefixtures("role_env")
def test_accounts_can_hold_a_role_created_from_the_cli(capsys):
    _invoke_json(capsys, ["create", "AUDITOR", "--permission", "READ_ALL_AGENTS"])

    assert (
        run(
            argv=[
                "account",
                "create",
                "alice",
                "--role",
                "AUDITOR",
                "--password",
                "pw",
                "--json",
            ]
        )
        == EXIT_OK
    )
    assert json.loads(capsys.readouterr().out)["result"]["role"] == "AUDITOR"

    held = _invoke_json(capsys, ["delete", "AUDITOR", "--yes"], expected=EXIT_USAGE)
    assert "(alice)" in held["errors"][0]["message"]


def test_role_without_a_subcommand_prints_help(capsys):
    assert run(argv=["role"]) == EXIT_USAGE
    assert "usage: consortium role" in capsys.readouterr().out


@pytest.mark.usefixtures("role_env")
def test_update_can_clear_every_permission(capsys):
    _invoke_json(capsys, ["create", "AUDITOR", "--permission", "READ_ALL_AGENTS"])

    cleared = _invoke_json(capsys, ["update", "AUDITOR", "--clear-permissions"])
    assert cleared["result"]["changed_fields"] == ["permissions"]
    assert _invoke_json(capsys, ["show", "AUDITOR"])["result"]["permissions"] == []

    code = run(
        argv=[
            "role",
            "update",
            "AUDITOR",
            "--clear-permissions",
            "--permission",
            "READ_ALL_AGENTS",
        ]
    )
    assert code == EXIT_USAGE


@pytest.mark.usefixtures("role_env")
@pytest.mark.parametrize(
    ("selector", "message"),
    [
        ("ROOT", "ROOT"),
        # Held by an account, which the error names.
        ("OPERATOR", "operator"),
    ],
)
def test_delete_checks_the_role_before_asking(capsys, monkeypatch, selector, message):
    from consortium.cli.ui import widgets

    confirm = Mock(return_value=True)
    monkeypatch.setattr(widgets, "confirm", confirm)
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)

    failed = _invoke_json(capsys, ["delete", selector], expected=EXIT_USAGE)
    assert message in failed["errors"][0]["message"]
    confirm.assert_not_called()


@pytest.mark.usefixtures("role_env")
def test_delete_confirmation_names_the_role_given_by_id(capsys, monkeypatch):
    from consortium.cli.ui import widgets

    role_id = _invoke_json(capsys, ["create", "AUDITOR"])["result"]["role_id"]
    confirm = Mock(return_value=True)
    monkeypatch.setattr(widgets, "confirm", confirm)
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)

    _invoke_json(capsys, ["delete", role_id])
    assert "AUDITOR" in confirm.call_args.kwargs["message"]
    assert "AUDITOR" not in _role_names(capsys)


@pytest.mark.usefixtures("role_env")
def test_list_shows_markup_characters_literally(capsys):
    _invoke_json(capsys, ["create", "BAD[/]", "--description", "Manages [agents]"])
    assert run(argv=["role", "list"]) == EXIT_OK
    out = " ".join(capsys.readouterr().out.split())
    assert "BAD[/]" in out and "Manages [agents]" in out
