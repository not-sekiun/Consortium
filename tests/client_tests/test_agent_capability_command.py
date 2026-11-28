from types import SimpleNamespace
from unittest.mock import AsyncMock, create_autospec

import pytest
from prompt_toolkit.completion import CompleteEvent
from prompt_toolkit.document import Document

from consortium.client.client_websockets_events_api import WebsocketsEventsAPI
from consortium.client.commands.interact_agent_interpreter_commands.agent_capability_command import (
    _generate_abbreviated_flags_from_option_name_list,
    construct_agent_capability_command,
)
from consortium.client.interpreters.interact_agent_interpreter import (
    InteractAgentInterpreter,
)
from consortium.client.models.interpreter_signal_models import ContinueSignal
from consortium.client.models.repl_state_model import ReplState
from consortium.client.repl_interface.custom_completer import CustomCompleter
from consortium.client.utils.options_utils import OptionType

pytestmark = pytest.mark.anyio


@pytest.fixture(scope="session")
def anyio_backend():
    return "asyncio"


def _option(
    name: str,
    *,
    option_type: OptionType = OptionType.SINGLE_VALUE_OPTION,
    value_type: str | None = "str",
    required: bool = False,
    default_value=None,
    available_values=None,
    description: str = "",
):
    data = {
        "name": name,
        "description": description or f"Option {name}",
        "option_type": option_type,
        "value_type": value_type,
        "required": required,
        "default_value": default_value,
    }
    if available_values is not None:
        data["available_values"] = available_values
    return data


def _capability(name: str, options: dict[str, dict]):
    return {
        "name": name,
        "description": f"Run {name}",
        "options": options,
    }


def _interpreter(capabilities: dict[str, dict]):
    task_mock = AsyncMock(return_value={"command": "cap", "task_id": "task-1"})
    rest_api = SimpleNamespace(task_agent_by_agent_id=task_mock)
    websockets_api = create_autospec(WebsocketsEventsAPI, instance=True)
    websockets_api.connected = False
    session = SimpleNamespace(
        rest_api=rest_api,
        websockets_api=websockets_api,
        completion_store=SimpleNamespace(manages=lambda _sentinel: False),
    )
    interpreter = InteractAgentInterpreter(
        client_session=session,
        repl_state=ReplState(),
        agent={
            "agent_id": "agent-1",
            "name": "Agent",
            "agent_type": {"agent_capabilities": capabilities},
        },
    )
    return interpreter, task_mock


async def _run_input(interpreter: InteractAgentInterpreter, raw_input: str):
    parsed = interpreter.command_registry.parse_input_string(
        raw_input, interpreter.repl_state.aliases
    )
    return await interpreter.command_registry.dispatch(
        parsed, interpreter._build_command_context
    )


async def _completions(completer: CustomCompleter, text: str) -> list[str]:
    return [
        completion.text
        async for completion in completer.get_completions_async(
            Document(text), CompleteEvent(completion_requested=True)
        )
    ]


def test_abbreviated_flags_respect_reserved_and_return_none_when_exhausted():
    flags = _generate_abbreviated_flags_from_option_name_list(
        ["h", "t", "host", "ho"],
        reserved_flags={"-h", "-t"},
    )

    assert flags == {
        "h": None,
        "t": None,
        "host": "-ho",
        "ho": None,
    }


async def test_reserved_flag_and_option_name_collisions_on_entry_and_dispatch(capsys):
    capability = _capability(
        "probe",
        {
            "h": _option("h", default_value="h_default"),
            "t": _option("t", default_value="t_default"),
            "help": _option("help", default_value="help_default"),
            "value-type": _option("value-type", default_value="vt_default"),
            "help-full": _option("help-full", default_value="hf_default"),
            "host": _option("host", default_value="localhost"),
            "ho": _option("ho", default_value="short_ho"),
        },
    )
    interpreter, task_mock = _interpreter({"probe": capability})

    await interpreter._enter()
    command = interpreter.commands["probe"]
    assert command._original_to_normalized_name_map["help"] == "help_1"
    assert command._original_to_normalized_name_map["value-type"] == "value_type_1"
    assert command._original_to_normalized_name_map["help-full"] == "help_full_1"

    await _run_input(interpreter, "probe --help")
    assert "usage: probe" in capsys.readouterr().out
    task_mock.assert_not_awaited()

    await _run_input(interpreter, "probe --help-full")
    assert "Examples:" in capsys.readouterr().out
    task_mock.assert_not_awaited()

    signal = await _run_input(
        interpreter,
        "probe --h v1 --t v2 --help_1 v3 --value_type_1 42:int --help_full_1 v5 -hos hval -ho ho2",
    )
    assert isinstance(signal, ContinueSignal)
    task_mock.assert_awaited_once_with(
        agent_id="agent-1",
        command="probe",
        arguments={
            "h": "v1",
            "t": "v2",
            "help": "v3",
            "value-type": 42,
            "help-full": "v5",
            "host": "hval",
            "ho": "ho2",
        },
    )


@pytest.mark.parametrize(
    ("raw_input", "expected_count", "expected_port"),
    [
        ("scan 5 --port 8080", 5, 8080),
        ("scan 5:str --port 8080:str", "5", "8080"),
        ("scan 5.5:float --port 80.5:float", 5.5, 80.5),
        ("scan true:bool --port false:bool", True, False),
        ("scan 5 --port 8080 -t str", "5", "8080"),
        ("scan 5:int --port 8080:int -t str", 5, 8080),
    ],
)
async def test_inline_annotations_and_type_flag_override_numeric_options(
    raw_input, expected_count, expected_port
):
    capability = _capability(
        "scan",
        {
            "count": _option("count", value_type="int", required=True),
            "port": _option(
                "port", value_type="int", required=False, default_value=443
            ),
        },
    )
    interpreter, task_mock = _interpreter({"scan": capability})
    await interpreter._enter()

    signal = await _run_input(interpreter, raw_input)

    assert isinstance(signal, ContinueSignal)
    task_mock.assert_awaited_once()
    arguments = task_mock.call_args.kwargs["arguments"]
    assert arguments["count"] == expected_count
    assert type(arguments["count"]) is type(expected_count)
    assert arguments["port"] == expected_port
    assert type(arguments["port"]) is type(expected_port)


async def test_unpassed_numeric_default_preserves_int_when_type_flag_is_passed():
    capability = _capability(
        "listen",
        {
            "host": _option("host", value_type="str", required=True),
            "port": _option(
                "port", value_type="int", required=False, default_value=8080
            ),
        },
    )
    interpreter, task_mock = _interpreter({"listen": capability})
    await interpreter._enter()

    signal = await _run_input(interpreter, "listen 127 -t str")

    assert isinstance(signal, ContinueSignal)
    task_mock.assert_awaited_once()
    arguments = task_mock.call_args.kwargs["arguments"]
    assert arguments["host"] == "127"
    assert type(arguments["host"]) is str
    assert arguments["port"] == 8080
    assert type(arguments["port"]) is int


async def test_flag_passed_without_value_falls_back_to_typed_default():
    capability = _capability(
        "listen",
        {
            "port": _option(
                "port", value_type="int", required=False, default_value=8080
            ),
        },
    )
    interpreter, task_mock = _interpreter({"listen": capability})
    await interpreter._enter()

    signal = await _run_input(interpreter, "listen --port -t str")

    assert isinstance(signal, ContinueSignal)
    arguments = task_mock.call_args.kwargs["arguments"]
    assert arguments["port"] == 8080
    assert type(arguments["port"]) is int


@pytest.mark.parametrize("raw_input", ["scan not_an_int", "scan 1 --port bad"])
async def test_invalid_numeric_value_prints_error_and_continues(raw_input, capsys):
    capability = _capability(
        "scan",
        {
            "count": _option("count", value_type="int", required=True),
            "port": _option(
                "port", value_type="int", required=False, default_value=8080
            ),
        },
    )
    interpreter, task_mock = _interpreter({"scan": capability})
    await interpreter._enter()
    capsys.readouterr()

    signal = await _run_input(interpreter, raw_input)

    assert isinstance(signal, ContinueSignal)
    task_mock.assert_not_awaited()
    assert "Failed to convert value" in capsys.readouterr().out


def test_command_instances_do_not_share_state():
    first = construct_agent_capability_command(
        _capability(
            "first",
            {
                "pos": _option("pos", required=True),
                "verbose": _option(
                    "verbose", value_type="bool", required=False, default_value=False
                ),
            },
        )
    )
    second = construct_agent_capability_command(
        _capability(
            "second",
            {
                "other": _option("other", required=False, default_value="x"),
            },
        )
    )

    assert first._positional_option_names == {"pos"}
    assert second._positional_option_names == set()
    assert first._flag_toggle_option_names == {"verbose"}
    assert second._flag_toggle_option_names == set()
    assert set(first._original_to_normalized_name_map) == {"pos", "verbose"}
    assert set(second._original_to_normalized_name_map) == {"other"}


async def test_capability_completions_for_flags_value_types_and_choices():
    capability = _capability(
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
                required=False,
                available_values=["json", "text"],
            ),
            "h": _option("h", required=False, default_value="1"),
            "tags": _option(
                "tags",
                option_type=OptionType.TOGGLEABLE_CHOICES_VALUE_OPTION,
                required=False,
                available_values=["fast", "safe"],
            ),
        },
    )
    interpreter, _ = _interpreter({"deploy": capability})
    await interpreter._enter()
    completer = interpreter.completer

    assert set(await _completions(completer, "deploy ")) == {"dev", "prod"}
    assert set(await _completions(completer, "deploy dev ")) == {
        "auth",
        r"two\ words",
    }
    assert await _completions(completer, 'deploy dev "two ') == ['"two words']
    assert set(await _completions(completer, "deploy dev auth ")) == {
        "auth",
        r"two\ words",
    }

    flag_completions = set(await _completions(completer, "deploy -"))
    assert flag_completions == {
        "--format",
        "-f",
        "--h",
        "--tags",
        "-ta",
        "--value-type",
        "-t",
        "--help-full",
    }
    assert "-h" not in flag_completions

    assert set(await _completions(completer, "deploy -t ")) == {
        "str",
        "int",
        "float",
        "bool",
    }
    assert set(await _completions(completer, "deploy --value-type f")) == {"float"}
    assert set(await _completions(completer, "deploy --format ")) == {"json", "text"}
    assert set(await _completions(completer, "deploy -f ")) == {"json", "text"}
    assert set(await _completions(completer, "deploy --tags ")) == {"fast", "safe"}
    assert set(await _completions(completer, "deploy --tags fast ")) == {
        "fast",
        "safe",
    }
    assert (
        set(await _completions(completer, "deploy --tags fast -")) == flag_completions
    )


async def test_capability_completions_offer_flags_after_single_positional_slots():
    capability = _capability(
        "ping",
        {
            "mode": _option(
                "mode",
                option_type=OptionType.CHOICE_VALUE_OPTION,
                required=True,
                available_values=["icmp", "tcp"],
            ),
            "count": _option(
                "count", value_type="int", required=False, default_value=1
            ),
        },
    )
    interpreter, _ = _interpreter({"ping": capability})
    await interpreter._enter()

    assert set(await _completions(interpreter.completer, "ping ")) == {"icmp", "tcp"}
    assert set(await _completions(interpreter.completer, "ping --count ")) == set()
    assert set(await _completions(interpreter.completer, "ping icmp ")) == {
        "--count",
        "-c",
        "--value-type",
        "-t",
        "--help-full",
    }
    assert set(await _completions(interpreter.completer, "ping -t str ")) == {
        "icmp",
        "tcp",
    }
