from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from prompt_toolkit import HTML
from prompt_toolkit.formatted_text import to_formatted_text

from consortium.client.interpreters.agents_interpreter import AgentsInterpreter
from consortium.client.interpreters.disconnected_interpreter import (
    DisconnectedInterpreter,
)
from consortium.client.interpreters.generators_interpreter import GeneratorsInterpreter
from consortium.client.interpreters.home_interpreter import HomeInterpreter
from consortium.client.interpreters.interact_agent_interpreter import (
    InteractAgentInterpreter,
)
from consortium.client.interpreters.listeners_interpreter import ListenersInterpreter
from consortium.client.interpreters.use_agent_template_interpreter import (
    UseAgentTemplateInterpreter,
)
from consortium.client.interpreters.use_listener_template_interpreter import (
    UseListenerTemplateInterpreter,
)
from consortium.client.models.interpreter_context_models import (
    BaseInterpreterContext,
    InteractAgentInterpreterContext,
    UseAgentTemplateInterpreterContext,
    UseListenerTemplateInterpreterContext,
)
from consortium.client.repl_interface.completion_store import CompletionStore


@pytest.fixture
def session():
    rest_api = SimpleNamespace()
    websockets_api = SimpleNamespace(
        connected=False,
        subscribe_to_events=AsyncMock(),
        unsubscribe_from_events=AsyncMock(),
    )
    return SimpleNamespace(
        rest_api=rest_api,
        websockets_api=websockets_api,
        completion_store=CompletionStore(rest_api, websockets_api),
    )


@pytest.mark.parametrize(
    ("interpreter_type", "context_factory"),
    [
        (
            InteractAgentInterpreter,
            lambda name, identifier: InteractAgentInterpreterContext(
                agent={
                    "name": name,
                    "agent_id": identifier,
                    "agent_type": {"agent_capabilities": {}},
                }
            ),
        ),
        (
            UseAgentTemplateInterpreter,
            lambda name, identifier: UseAgentTemplateInterpreterContext(
                agent_template={
                    "name": name,
                    "agent_template_id": identifier,
                    "options": {},
                }
            ),
        ),
        (
            UseListenerTemplateInterpreter,
            lambda name, identifier: UseListenerTemplateInterpreterContext(
                listener_template={
                    "name": name,
                    "listener_template_id": identifier,
                    "options": {},
                }
            ),
        ),
    ],
)
def test_dynamic_prompts_escape_xml_special_characters(
    session, interpreter_type, context_factory
):
    name = "R&D <box> {1}"
    identifier = "id&<1>"
    interpreter = interpreter_type(
        client_session=session,
        interpreter_context=context_factory(name, identifier),
    )

    assert isinstance(interpreter.prompt_reader._prompt, HTML)
    rendered = "".join(
        text for _, text in to_formatted_text(interpreter.prompt_reader._prompt)
    )
    assert name in rendered
    assert identifier in rendered


@pytest.mark.parametrize(
    ("interpreter_type", "expected_text"),
    [
        (DisconnectedInterpreter, "Consortium\n> "),
        (HomeInterpreter, "Consortium (Home)\n> "),
        (AgentsInterpreter, "Consortium (Agents)\n> "),
        (ListenersInterpreter, "Consortium (Listeners)\n> "),
        (GeneratorsInterpreter, "Consortium (Generators)\n> "),
    ],
)
def test_static_interpreters_use_html_prompts(session, interpreter_type, expected_text):
    if interpreter_type is DisconnectedInterpreter:
        interpreter = interpreter_type(interpreter_context=BaseInterpreterContext())
    else:
        interpreter = interpreter_type(
            client_session=session,
            interpreter_context=BaseInterpreterContext(),
        )

    assert isinstance(interpreter.prompt_reader._prompt, HTML)
    rendered = "".join(
        text for _, text in to_formatted_text(interpreter.prompt_reader._prompt)
    )
    assert rendered == expected_text
