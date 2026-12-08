import asyncio
import json

import pytest

from consortium.client.interpreters.disconnected_interpreter import (
    DisconnectedInterpreter,
)
from consortium.client.interpreters.home_interpreter import HomeInterpreter
from consortium.client.models.alias_models import Alias
from consortium.client.models.repl_state_model import ReplState
from tests.client_tests.conftest import connect_session, typed_input

pytestmark = pytest.mark.anyio

# `alias load`, typed at a disconnected and a connected prompt. Checks are on the
# aliases the prompt has afterwards, the default alias file, and what the user was told.


@pytest.fixture
def alias_file(alias_file, tmp_path, monkeypatch):
    # Relative paths keep typed lines free of platform path separators.
    monkeypatch.chdir(tmp_path)
    alias_file.write_text(
        json.dumps({"local_aliases": {"loaded": "help"}, "global_aliases": {}}),
        encoding="utf-8",
    )
    return alias_file


@pytest.fixture(params=["disconnected", "connected"])
async def load(request, client_sessions):
    # Types `alias load <arguments>` at the prompt; returns the aliases afterwards.
    session = (
        await connect_session(client_sessions) if request.param == "connected" else None
    )

    async def type_load(aliases: dict[str, Alias], arguments: str = "") -> dict:
        repl_state = ReplState(aliases=aliases)
        interpreter = (
            DisconnectedInterpreter(repl_state=repl_state)
            if session is None
            else HomeInterpreter(client_session=session, repl_state=repl_state)
        )
        with typed_input(f"alias load {arguments}".strip(), "exit"):
            await asyncio.wait_for(interpreter.run(), 10)
        return repl_state.aliases

    return type_load


async def test_loading_without_a_path_reloads_the_default_file(alias_file, load):
    aliases = await load({"old": Alias(command="home", is_global=False)})

    assert aliases == {"loaded": Alias(command="help", is_global=False)}


async def test_loading_a_custom_file_leaves_the_default_file_alone(
    alias_file, tmp_path, load
):
    default_contents = alias_file.read_bytes()
    (tmp_path / "custom aliases.json").write_text(
        '{"local_aliases": {}, "global_aliases": {"custom": "home"}}',
        encoding="utf-8",
    )

    aliases = await load({}, '"custom aliases.json"')

    assert aliases == {"custom": Alias(command="home", is_global=True)}
    assert alias_file.read_bytes() == default_contents


@pytest.mark.parametrize("contents", [None, "invalid JSON", "[]", "{}"])
async def test_a_failed_load_keeps_the_current_aliases(
    alias_file, tmp_path, load, capsys, contents
):
    if contents is not None:
        (tmp_path / "invalid.json").write_text(contents, encoding="utf-8")
    capsys.readouterr()

    aliases = await load(
        {"old": Alias(command="help", is_global=False)}, "invalid.json"
    )

    assert aliases == {"old": Alias(command="help", is_global=False)}
    output = capsys.readouterr().out
    assert "invalid.json" in output
    assert "[-]" in output


async def test_loading_an_empty_configuration_clears_the_aliases(alias_file, load):
    alias_file.write_text(
        '{"local_aliases": {}, "global_aliases": {}}', encoding="utf-8"
    )

    aliases = await load({"old": Alias(command="help", is_global=False)})

    assert aliases == {}
