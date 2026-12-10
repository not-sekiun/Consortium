import asyncio
from collections import deque
from contextlib import contextmanager
from unittest.mock import Mock

import pytest
from prompt_toolkit import HTML
from prompt_toolkit.application import create_app_session
from prompt_toolkit.history import InMemoryHistory
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput

import consortium.client.repl_interface.prompt_reader as reader_module
from consortium.client.repl_interface.custom_completer import CustomCompleter
from consortium.client.repl_interface.prompt_reader import PromptReader

pytestmark = pytest.mark.anyio


@pytest.fixture
def terminal(monkeypatch):
    state = {"patched": False, "patch_count": 0}

    @contextmanager
    def patch_stdout(*, raw):
        assert raw is True
        assert not state["patched"]
        state["patched"] = True
        state["patch_count"] += 1
        try:
            yield
        finally:
            state["patched"] = False

    class Session:
        def __init__(self, **kwargs):
            self.__dict__.update(kwargs)
            self.lines = deque()
            self.messages = []

        async def prompt_async(self, *, message):
            assert state["patched"]
            if message is not None:
                self.message = message
            self.messages.append(self.message)
            result = self.lines.popleft()
            if isinstance(result, BaseException):
                raise result
            return result

    session = Session(message="> ")
    factory = Mock(return_value=session)
    echo = Mock(side_effect=lambda *args, **kwargs: assert_unpatched(state))
    monkeypatch.setattr(reader_module, "PromptSession", factory)
    monkeypatch.setattr(reader_module, "patch_stdout", patch_stdout)
    monkeypatch.setattr(reader_module, "print_formatted_text", echo)
    return session, factory, echo, state


def assert_unpatched(state):
    assert not state["patched"]


def _reader(lines=()):
    return PromptReader(
        prompt="> ",
        completer=CustomCompleter(lambda: {}),
        toolbar_callback=lambda: HTML("toolbar"),
        resource_commands=deque(lines),
    )


async def test_minimal_prompt_reader_defaults_optional_features_off(terminal):
    session, factory, echo, state = terminal
    reader = PromptReader(prompt="> ")
    session.lines.append("help")

    assert await reader.read_complete_input() == "help"

    factory.assert_called_once()
    assert factory.call_args.kwargs["message"] == "> "
    assert factory.call_args.kwargs["completer"] is None
    assert factory.call_args.kwargs["history"] is None
    assert factory.call_args.kwargs["bottom_toolbar"] is None
    assert factory.call_args.kwargs["complete_while_typing"] is False
    assert state == {"patched": False, "patch_count": 1}
    echo.assert_not_called()


async def test_queued_commands_echo_in_order_without_creating_a_terminal(terminal):
    _, factory, echo, state = terminal
    reader = _reader(["help", "alias"])

    factory.assert_not_called()
    assert await reader.read_complete_input() == "help"
    assert await reader.read_complete_input() == "alias"

    factory.assert_not_called()
    assert echo.call_args_list[0].args[0].value.endswith("</b>")
    assert "[RC]" in echo.call_args_list[0].args[0].value
    assert echo.call_args_list[0].args[1] == "> "
    assert echo.call_args_list[0].kwargs == {"end": ""}
    assert echo.call_args_list[1].args == ("help",)
    assert echo.call_args_list[3].args == ("alias",)
    assert state["patch_count"] == 0


async def test_interactive_reads_reuse_session_and_bind_live_toolbar(terminal):
    session, factory, echo, state = terminal
    completer = CustomCompleter(lambda: {})
    toolbar = lambda: HTML("toolbar")  # noqa: E731
    reader = PromptReader(prompt="> ", completer=completer, toolbar_callback=toolbar)
    session.lines.extend(["help", "alias"])

    assert await reader.read_complete_input() == "help"
    assert await reader.read_complete_input() == "alias"

    factory.assert_called_once()
    assert factory.call_args.kwargs["message"] == "> "
    assert factory.call_args.kwargs["completer"] is completer
    assert factory.call_args.kwargs["bottom_toolbar"] is toolbar
    assert factory.call_args.kwargs["complete_while_typing"] is True
    assert state == {"patched": False, "patch_count": 2}
    echo.assert_not_called()


@pytest.mark.parametrize("queued_lines", [0, 1, 3])
async def test_multiline_can_transition_from_queue_to_terminal(terminal, queued_lines):
    session, factory, echo, state = terminal
    lines = ['echo "first', "second", 'third"']
    reader = _reader(lines[:queued_lines])
    session.lines.extend(lines[queued_lines:] + ["next"])

    assert await reader.read_complete_input() == 'echo "first\nsecond\nthird"'

    assert session.message == "> "
    assert state["patch_count"] == 3 - queued_lines
    for call in echo.call_args_list[2::2]:
        assert call.args[1] == ". "
    if queued_lines == 3:
        factory.assert_not_called()
    assert await reader.read_complete_input() == "next"
    factory.assert_called_once()
    assert session.messages[-1] == "> "
    assert not state["patched"]


@pytest.mark.parametrize(
    "error", [KeyboardInterrupt(), EOFError(), asyncio.CancelledError()]
)
@pytest.mark.parametrize("queued_start", [False, True])
async def test_interrupted_multiline_restores_prompt(terminal, error, queued_start):
    session, _, _, state = terminal
    reader = _reader(['echo "first'] if queued_start else [])
    if not queued_start:
        session.lines.append('echo "first')
    session.lines.extend([error, "help"])

    with pytest.raises(type(error)):
        await reader.read_complete_input()

    assert session.message == "> "
    assert not state["patched"]
    assert await reader.read_complete_input() == "help"
    assert session.messages[-1] == "> "


async def test_real_pipe_input_reads_multiline_and_the_following_command():
    with (
        create_pipe_input() as pipe,
        create_app_session(input=pipe, output=DummyOutput()),
    ):
        reader = _reader()
        pipe.send_text('echo "first\nsecond"\nhelp\n')

        assert await reader.read_complete_input() == 'echo "first\nsecond"'
        assert await reader.read_complete_input() == "help"


async def test_shared_history_persists_across_prompt_readers():
    history = InMemoryHistory()
    with (
        create_pipe_input() as pipe,
        create_app_session(input=pipe, output=DummyOutput()),
    ):
        first = PromptReader(prompt="> ", history=history)
        second = PromptReader(prompt="> ", history=history)

        pipe.send_text("agents\n")
        assert await first.read_complete_input() == "agents"

        pipe.send_text("\x1b[A\n")
        assert await second.read_complete_input() == "agents"
        assert history.get_strings() == ["agents"]


# The resource an interpreter focuses on, as the model named `model_name`.
def _focused(model_name: str, **fields):
    from consortium.api.models import (
        agent_models,
        agent_template_models,
        listener_template_models,
    )
    from tests.client_tests.wire_payloads import wire_model

    for module in (agent_models, agent_template_models, listener_template_models):
        if hasattr(module, model_name):
            return wire_model(getattr(module, model_name), **fields)
    raise AssertionError(model_name)


@pytest.mark.parametrize(
    ("interpreter_type", "focus_kwargs_factory"),
    [
        (
            "InteractAgentInterpreter",
            lambda name, identifier: {
                "agent": _focused(
                    "AgentModel",
                    name=name,
                    agent_id=identifier,
                    agent_type={"agent_capabilities": {}},
                )
            },
        ),
        (
            "UseAgentTemplateInterpreter",
            lambda name, identifier: {
                "agent_template": _focused(
                    "AgentTemplateModel", name=name, agent_template_id=identifier
                )
            },
        ),
        (
            "UseListenerTemplateInterpreter",
            lambda name, identifier: {
                "listener_template": _focused(
                    "ListenerTemplateModel", name=name, listener_template_id=identifier
                )
            },
        ),
    ],
)
async def test_dynamic_prompts_escape_xml_special_characters(
    terminal, interpreter_type, focus_kwargs_factory
):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from prompt_toolkit import HTML
    from prompt_toolkit.formatted_text import to_formatted_text

    from consortium.client.interpreters.interact_agent_interpreter import (
        InteractAgentInterpreter,
    )
    from consortium.client.interpreters.use_agent_template_interpreter import (
        UseAgentTemplateInterpreter,
    )
    from consortium.client.interpreters.use_listener_template_interpreter import (
        UseListenerTemplateInterpreter,
    )
    from consortium.client.models.repl_state_model import ReplState
    from consortium.client.repl_interface.completion_store import CompletionStore

    classes = {
        "InteractAgentInterpreter": InteractAgentInterpreter,
        "UseAgentTemplateInterpreter": UseAgentTemplateInterpreter,
        "UseListenerTemplateInterpreter": UseListenerTemplateInterpreter,
    }
    rest_api = SimpleNamespace()
    websockets_api = SimpleNamespace(
        connected=False,
        subscribe_to_events=AsyncMock(),
        unsubscribe_from_events=AsyncMock(),
    )
    session = SimpleNamespace(
        rest_api=rest_api,
        websockets_api=websockets_api,
        completion_store=CompletionStore(rest_api, websockets_api),
    )

    name = "R&D <box> {1}"
    # Template ids are UUIDs, so only an agent's id can carry XML special characters.
    identifier = (
        "id&<1>"
        if interpreter_type == "InteractAgentInterpreter"
        else "f6a7b8c9-d0e1-4f2a-9b3c-4d5e6f7a8b92"
    )
    interpreter = classes[interpreter_type](
        client_session=session,
        repl_state=ReplState(),
        **focus_kwargs_factory(name, identifier),
    )

    # The prompt is what the terminal is asked to show when a line is read.
    prompt_session, _, _, _ = terminal
    prompt_session.lines.append("help")
    await interpreter.prompt_reader.read_complete_input()
    shown = prompt_session.messages[0]

    assert isinstance(shown, HTML)
    rendered = "".join(text for _, text in to_formatted_text(shown))
    assert name in rendered
    assert identifier in rendered
