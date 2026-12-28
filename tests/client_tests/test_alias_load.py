import asyncio
import json
from pathlib import Path

import pytest

from consortium.client.client import Client
from consortium.client.client_config import load_client_config
from consortium.client.interpreters.disconnected_interpreter import (
    DisconnectedInterpreter,
)
from consortium.client.interpreters.home_interpreter import HomeInterpreter
from consortium.client.models.repl_state_model import ReplState
from tests.client_tests.conftest import (
    connect_session,
    typed_input,
    write_client_config,
)

pytestmark = pytest.mark.anyio

# The `alias` command, typed at a disconnected and a connected prompt. Checks are on the
# aliases the prompt has afterwards, the files, and what the user was told.


@pytest.fixture
def config_file(config_file):
    write_client_config(
        config_file, aliases={"local": {"?": "help"}, "global": {"@": "alias"}}
    )
    return config_file


@pytest.fixture
def alias_file(alias_file, tmp_path, monkeypatch):
    # Relative paths keep typed lines free of platform path separators.
    monkeypatch.chdir(tmp_path)
    return alias_file


# Types lines at a prompt that keeps its state between calls, starting from what the
# client starts with; returns the command of each alias afterwards.
@pytest.fixture(params=["disconnected", "connected"])
async def type_lines(request, client_sessions):
    session = (
        await connect_session(client_sessions) if request.param == "connected" else None
    )
    repl_state = ReplState()

    async def type_lines(*lines: str) -> dict[str, str]:
        interpreter = (
            DisconnectedInterpreter(repl_state=repl_state)
            if session is None
            else HomeInterpreter(client_session=session, repl_state=repl_state)
        )
        with typed_input(*lines, "exit"):
            await asyncio.wait_for(interpreter.run(), 10)
        return {name: alias.command for name, alias in repl_state.aliases.items()}

    return type_lines


def _save(path: Path, **aliases: str) -> None:
    path.write_text(
        json.dumps({"local_aliases": aliases, "global_aliases": {}}), encoding="utf-8"
    )


def _saved(path: Path) -> dict[str, dict[str, str]]:
    return json.loads(path.read_text(encoding="utf-8"))


async def test_the_client_starts_with_configured_and_saved_aliases(
    alias_file, config_file, client_sessions, fake_server, terminal, monkeypatch
):
    monkeypatch.setenv("TERM", "xterm-256color")
    _save(alias_file, saved="home", **{"@": "exec"})
    client = Client(
        config=load_client_config(path=config_file),
        config_path=config_file,
        startup_server=None,
    )

    with typed_input("alias list", "exit"):
        await asyncio.wait_for(client.run(), 10)

    output = terminal.export_text()
    # The saved `@` replaces the configured one, although that one is global.
    for command in ("help", "home", "exec"):
        assert f"│ {command} " in output
    assert "│ alias " not in output


async def test_loading_without_a_path_reads_both_files_again(
    alias_file, config_file, type_lines
):
    _save(alias_file, saved="home")
    assert await type_lines("alias load") == {
        "?": "help",
        "@": "alias",
        "saved": "home",
    }

    write_client_config(config_file, aliases={"local": {"new": "help"}})
    alias_file.unlink()

    assert await type_lines("alias load") == {"new": "help"}
    assert not alias_file.exists()


async def test_loading_a_file_replaces_the_aliases_without_saving(
    alias_file, tmp_path, type_lines
):
    _save(alias_file, saved="home")
    _save(tmp_path / "custom aliases.json", custom="home")
    before = alias_file.read_bytes()

    aliases = await type_lines("alias load", 'alias load "custom aliases.json"')

    assert aliases == {"custom": "home"}
    assert alias_file.read_bytes() == before

    # Setting one afterwards saves only that one, next to those saved before.
    aliases = await type_lines("alias set x help")

    assert aliases == {"custom": "home", "x": "help"}
    assert _saved(alias_file)["local_aliases"] == {"saved": "home", "x": "help"}


@pytest.mark.parametrize("contents", [None, "invalid JSON", "[]", "{}"])
async def test_a_failed_load_keeps_the_current_aliases(
    alias_file, tmp_path, type_lines, capsys, contents
):
    if contents is not None:
        (tmp_path / "invalid.json").write_text(contents, encoding="utf-8")

    aliases = await type_lines("alias load", "alias load invalid.json")

    assert aliases == {"?": "help", "@": "alias"}
    output = capsys.readouterr().out
    assert "invalid.json" in output
    assert "[-]" in output


@pytest.mark.parametrize("broken", ["config_file", "alias_file"])
async def test_a_failed_reload_keeps_the_current_aliases(
    alias_file, config_file, type_lines, capsys, broken
):
    _save(alias_file, saved="home")
    before = await type_lines("alias load")
    path = {"config_file": config_file, "alias_file": alias_file}[broken]
    path.write_text("{", encoding="utf-8")

    assert await type_lines("alias load") == before
    assert path.name in capsys.readouterr().out


async def test_setting_an_alias_saves_only_what_was_set(
    alias_file, config_file, type_lines
):
    config = config_file.read_bytes()
    alias_file.unlink()

    aliases = await type_lines("alias load", "alias set x help", "alias set -g y home")

    assert aliases == {"?": "help", "@": "alias", "x": "help", "y": "home"}
    assert _saved(alias_file) == {
        "local_aliases": {"x": "help"},
        "global_aliases": {"y": "home"},
    }
    assert config_file.read_bytes() == config


async def test_unsetting_an_alias_brings_back_the_configured_one(
    alias_file, type_lines, capsys
):
    aliases = await type_lines("alias load", "alias set ? home", "y")
    assert aliases["?"] == "home"

    aliases = await type_lines("alias unset ?")

    assert aliases == {"?": "help", "@": "alias"}
    assert _saved(alias_file) == {"local_aliases": {}, "global_aliases": {}}
    assert "is 'help' again" in capsys.readouterr().out


async def test_a_configured_alias_cannot_be_unset(alias_file, type_lines, capsys):
    before = alias_file.read_bytes()

    aliases = await type_lines("alias load", "alias unset ?")

    assert aliases == {"?": "help", "@": "alias"}
    assert alias_file.read_bytes() == before
    assert "client_config.yaml" in capsys.readouterr().out


@pytest.mark.parametrize("line", ["alias set y help", "alias unset saved"])
async def test_a_broken_alias_file_is_not_overwritten(
    alias_file, type_lines, capsys, line
):
    _save(alias_file, saved="home")
    before = await type_lines("alias load")
    alias_file.write_text("{", encoding="utf-8")

    assert await type_lines(line) == before
    assert alias_file.read_text(encoding="utf-8") == "{"
    assert "valid JSON data" in capsys.readouterr().out


async def test_a_global_alias_can_be_replaced_and_unset_by_name(alias_file, type_lines):
    aliases = await type_lines("alias set -g srv help", "alias set -g srv home", "y")
    assert aliases == {"srv": "home"}

    assert await type_lines("alias unset srv") == {}
    assert _saved(alias_file) == {"local_aliases": {}, "global_aliases": {}}


async def test_an_alias_for_the_alias_command_takes_names_as_typed(
    alias_file, type_lines
):
    aliases = await type_lines(
        "alias set al alias", "al set -g srv help", "al unset srv"
    )

    assert aliases == {"al": "alias"}


async def test_an_alias_with_an_open_quote_is_not_set(alias_file, type_lines, capsys):
    saved = alias_file.read_text(encoding="utf-8")
    assert "oops" not in await type_lines('alias set oops "exec echo it\'s"')
    assert alias_file.read_text(encoding="utf-8") == saved
    assert "UnclosedQuotesError" in capsys.readouterr().out
