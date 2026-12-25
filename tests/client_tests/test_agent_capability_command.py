import asyncio
import functools
from unittest.mock import Mock, patch

import pytest

import consortium.client.commands.interact_agent_interpreter_commands.agent_capability_command as capability_module
from consortium.api.models.agent_models import AgentModel
from consortium.api.models.enums import OptionType
from consortium.api.models.option_models import (
    ChoiceValueOptionModel,
    DictionaryValueOptionModel,
    ListValueOptionModel,
    SingleValueOptionModel,
    ToggleableChoicesValueOptionModel,
)
from consortium.api.models.task_models import TaskModel
from consortium.client.interpreters.interact_agent_interpreter import (
    InteractAgentInterpreter,
)
from consortium.client.models.repl_state_model import ReplState
from tests.client_tests.completions import completions_for
from tests.client_tests.conftest import connect_session, running, typed_input
from tests.client_tests.wire_payloads import wire_model, wire_payload

pytestmark = pytest.mark.anyio

# An agent's capabilities become commands at the agent's prompt. These tests type them
# against the in-memory server and check the tasks the server received, or what tab
# completion offers while the interpreter runs.

_TASK_PATH = "/agents/agent-1/tasks"

# Every completion here is asked for with Tab.
_tab_completions = functools.partial(completions_for, completion_requested=True)


_OPTION_MODELS = {
    OptionType.SINGLE_VALUE_OPTION: SingleValueOptionModel,
    OptionType.LIST_VALUE_OPTION: ListValueOptionModel,
    OptionType.CHOICE_VALUE_OPTION: ChoiceValueOptionModel,
    OptionType.TOGGLEABLE_CHOICES_VALUE_OPTION: ToggleableChoicesValueOptionModel,
    OptionType.DICTIONARY_VALUE_OPTION: DictionaryValueOptionModel,
}


def _option(
    name: str,
    option_type: OptionType = OptionType.SINGLE_VALUE_OPTION,
    value_type: str | None = "str",
    required: bool = False,
    default_value=None,
    available_values=None,
):
    model = _OPTION_MODELS[option_type]
    data = {
        "name": name,
        "description": f"Option {name}",
        "option_type": option_type,
        "required": required,
        "default_value": default_value,
    }
    # Choice and toggleable choices options have no value type.
    if "value_type" in model.model_fields:
        data["value_type"] = value_type
    if available_values is not None:
        data["available_values"] = available_values
    return wire_payload(model, **data)


def _capability(name: str, options: dict[str, dict]):
    return {"name": name, "description": f"Run {name}", "options": options}


_SCAN = _capability(
    "scan",
    {
        "count": _option("count", value_type="int", required=True),
        "port": _option("port", value_type="int", default_value=443),
    },
)


@pytest.fixture
async def session(client_sessions, fake_server):
    fake_server.respond("POST", _TASK_PATH, 201, wire_payload(TaskModel, command="cap"))
    return await connect_session(client_sessions)


def _interpreter(session, *capabilities: dict) -> InteractAgentInterpreter:
    return InteractAgentInterpreter(
        client_session=session,
        repl_state=ReplState(),
        agent=wire_model(
            AgentModel,
            agent_id="agent-1",
            name="Agent",
            agent_type="TestAgent",
            capabilities={
                capability["name"]: capability for capability in capabilities
            },
        ),
    )


async def _type(session, fake_server, capabilities, *lines: str) -> list[dict]:
    # Returns the tasks the server received, as {"command", "arguments"} bodies, once
    # the command has confirmed each of them to the user.
    confirm = Mock(wraps=capability_module.print_info)
    with (
        typed_input(*lines, "exit"),
        patch.object(capability_module, "print_info", confirm),
    ):
        await asyncio.wait_for(_interpreter(session, *capabilities).run(), 10)
    tasks = [body["json"] for body in fake_server.bodies("POST", _TASK_PATH)]
    assert confirm.call_count == len(tasks)
    return tasks


async def test_options_named_like_reserved_flags_are_renamed_but_sent_as_named(
    session, fake_server, capsys
):
    probe = _capability(
        "probe",
        {
            name: _option(name, default_value=f"{name}_default")
            for name in ("h", "t", "help", "value-type", "help-full", "host", "ho")
        },
    )

    tasks = await _type(
        session,
        fake_server,
        [probe],
        # The reserved flags keep their meaning and send no task.
        "probe --help",
        "probe --help-full",
        "probe --h v1 --t v2 --help_1 v3 --value_type_1 42:int --help_full_1 v5 "
        "-hos hval -ho ho2",
    )

    assert "usage: probe" in capsys.readouterr().out
    assert tasks == [
        {
            "command": "probe",
            "arguments": {
                "h": "v1",
                "t": "v2",
                "help": "v3",
                "value-type": 42,
                "help-full": "v5",
                "host": "hval",
                "ho": "ho2",
            },
        }
    ]


@pytest.mark.parametrize(
    ("line", "expected_count", "expected_port"),
    [
        ("scan 5 --port 8080", 5, 8080),
        ("scan 5:str --port 8080:str", "5", "8080"),
        ("scan 5.5:float --port 80.5:float", 5.5, 80.5),
        ("scan true:bool --port false:bool", True, False),
        ("scan 5 --port 8080 -t str", "5", "8080"),
        ("scan 5:int --port 8080:int -t str", 5, 8080),
        # A default the user did not pass keeps its declared type.
        ("scan 127 -t str", "127", 443),
        # So does a flag passed without a value.
        ("scan 5 --port -t str", "5", 443),
    ],
)
async def test_inline_annotations_and_the_type_flag_set_the_sent_types(
    session, fake_server, line, expected_count, expected_port
):
    (task,) = await _type(session, fake_server, [_SCAN], line)

    arguments = task["arguments"]
    # JSON keeps the difference between 5, 5.0, "5" and true.
    assert arguments == {"count": expected_count, "port": expected_port}
    assert type(arguments["count"]) is type(expected_count)
    assert type(arguments["port"]) is type(expected_port)


@pytest.mark.parametrize("line", ["scan not_an_int", "scan 1 --port bad"])
async def test_an_unconvertible_value_sends_no_task(session, fake_server, capsys, line):
    tasks = await _type(session, fake_server, [_SCAN], line)

    assert tasks == []
    assert "[-]" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("option", "sent"),
    [
        (_option("x", required=True, default_value="exe"), {"x": "exe"}),
        (
            _option(
                "x",
                option_type=OptionType.LIST_VALUE_OPTION,
                required=True,
                default_value=["a"],
            ),
            {"x": ["a"]},
        ),
        (
            _option("x", option_type=OptionType.LIST_VALUE_OPTION, required=True),
            {"x": []},
        ),
        (
            _option("x", option_type=OptionType.DICTIONARY_VALUE_OPTION, required=True),
            {"x": {}},
        ),
        (
            _option(
                "x",
                option_type=OptionType.TOGGLEABLE_CHOICES_VALUE_OPTION,
                required=True,
                available_values=["a", "b"],
            ),
            {"x": {"a": False, "b": False}},
        ),
        (_option("x", value_type="bool", default_value=True), {"x": True}),
        # The server fills in None, which a capability can tell from False.
        (_option("x", value_type="bool"), {}),
    ],
)
async def test_a_capability_run_without_values_sends_what_the_server_accepts(
    session, fake_server, option, sent
):
    capability = _capability("cap", {"x": option})
    assert await _type(session, fake_server, [capability], "cap") == [
        {"command": "cap", "arguments": sent}
    ]


async def test_each_capability_keeps_its_own_positionals_and_toggles(
    session, fake_server
):
    first = _capability(
        "first",
        {
            "pos": _option("pos", required=True),
            "verbose": _option("verbose", value_type="bool", default_value=False),
        },
    )
    # The same names here: pos is an optional flag and verbose a plain value.
    second = _capability(
        "second",
        {
            "pos": _option("pos", default_value="p2"),
            "verbose": _option("verbose", default_value="x"),
        },
    )

    tasks = await _type(
        session, fake_server, [first, second], "first p1 --verbose", "second"
    )

    assert tasks == [
        {"command": "first", "arguments": {"pos": "p1", "verbose": True}},
        {"command": "second", "arguments": {"pos": "p2", "verbose": "x"}},
    ]


async def test_completions_offer_choices_flags_and_value_types(session):
    deploy = _capability(
        "deploy",
        {
            "env": _option(
                "env",
                option_type=OptionType.CHOICE_VALUE_OPTION,
                required=True,
                available_values=["dev", "prod"],
            ),
            "features": _option(
                "features",
                option_type=OptionType.TOGGLEABLE_CHOICES_VALUE_OPTION,
                required=True,
                available_values=["auth", "two words"],
            ),
            "format": _option(
                "format",
                option_type=OptionType.CHOICE_VALUE_OPTION,
                available_values=["json", "text"],
            ),
            "h": _option("h", default_value="1"),
            "tags": _option(
                "tags",
                option_type=OptionType.TOGGLEABLE_CHOICES_VALUE_OPTION,
                available_values=["fast", "safe"],
            ),
        },
    )
    interpreter = _interpreter(session, deploy)

    async with running(interpreter):
        complete = lambda text: _tab_completions(interpreter, text)  # noqa: E731
        assert await complete("deploy ") == {"dev", "prod"}
        assert await complete("deploy dev ") == {"auth", r"two\ words"}
        assert await complete('deploy dev "two ') == {'"two words'}
        assert await complete("deploy dev auth ") == {"auth", r"two\ words"}

        flags = await complete("deploy -")
        # -h stays help's, so the option named h gets only its long flag.
        assert flags == {
            "--format",
            "-f",
            "--h",
            "--tags",
            "-ta",
            "--value-type",
            "-t",
            "--help-full",
        }
        assert await complete("deploy -t ") == {"str", "int", "float", "bool"}
        assert await complete("deploy --value-type f") == {"float"}
        assert await complete("deploy --format ") == {"json", "text"}
        assert await complete("deploy -f ") == {"json", "text"}
        assert await complete("deploy --tags ") == {"fast", "safe"}
        assert await complete("deploy --tags fast ") == {"fast", "safe"}
        assert await complete("deploy --tags fast -") == flags


async def test_completions_offer_flags_once_positional_slots_are_filled(session):
    ping = _capability(
        "ping",
        {
            "mode": _option(
                "mode",
                option_type=OptionType.CHOICE_VALUE_OPTION,
                required=True,
                available_values=["icmp", "tcp"],
            ),
            "count": _option("count", value_type="int", default_value=1),
        },
    )
    interpreter = _interpreter(session, ping)

    async with running(interpreter):
        assert await _tab_completions(interpreter, "ping ") == {"icmp", "tcp"}
        assert await _tab_completions(interpreter, "ping --count ") == set()
        assert await _tab_completions(interpreter, "ping icmp ") == {
            "--count",
            "-c",
            "--value-type",
            "-t",
            "--help-full",
        }
        assert await _tab_completions(interpreter, "ping -t str ") == {"icmp", "tcp"}


async def test_capability_help_displays_opsec_safety_when_declared(
    session, fake_server, capsys
):
    loud = {
        **_capability("loud", {}),
        "opsec_level": {
            "level": "CRITICAL",
            "description": "High-fidelity detections that often alert immediately.",
            "reason": "Touches LSASS process memory.",
        },
    }
    unspecified = _capability("unspecified", {})

    await _type(session, fake_server, [loud, unspecified], "loud --help")
    loud_help = capsys.readouterr().out
    assert "OPSEC Safety:" in loud_help
    assert "CRITICAL" in loud_help
    assert "High-fidelity detections that often alert immediately." in loud_help
    assert "Touches LSASS process memory." in loud_help

    await _type(session, fake_server, [loud, unspecified], "unspecified --help")
    unspecified_help = capsys.readouterr().out
    assert "OPSEC Safety:" not in unspecified_help


# argparse uses percent signs for string formatting, also in the defaults it shows.
async def test_a_default_value_with_a_percent_sign_is_shown_and_sent(
    session, fake_server, capsys
):
    path = _option("path", default_value="%TEMP%\\out.txt")
    dump = _capability("dump", {"path": path})
    assert await _type(session, fake_server, [dump], "dump --help", "dump") == [
        {"command": "dump", "arguments": {"path": "%TEMP%\\out.txt"}}
    ]
    assert "%TEMP%\\out.txt" in capsys.readouterr().out
