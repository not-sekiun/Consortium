from __future__ import annotations

import asyncio
from argparse import Namespace
from io import StringIO
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from prompt_toolkit.application import create_app_session
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput
from rich.console import Console

import consortium.client.ui.options.rendering as option_rendering_module
from consortium.api.exceptions import RestAPIOperationError
from consortium.api.models.agent_generator_models import AgentGeneratorModel
from consortium.api.models.agent_template_models import AgentTemplateModel
from consortium.api.models.enums import OptionType
from consortium.api.models.listener_models import ListenerModel
from consortium.api.models.listener_template_models import ListenerTemplateModel
from consortium.client.commands.generators_interpreter_commands.agent_template import (
    AgentTemplateCommand as GeneratorsAgentTemplateCommand,
)
from consortium.client.commands.generators_interpreter_commands.agent_template_use import (
    AgentTemplateUseCommand as GeneratorsAgentTemplateUseCommand,
)
from consortium.client.commands.generators_interpreter_commands.generator_update import (
    GeneratorUpdateCommand,
)
from consortium.client.commands.listeners_interpreter_commands.listener_template import (
    ListenerTemplateCommand as ListenersListenerTemplateCommand,
)
from consortium.client.commands.listeners_interpreter_commands.listener_template_use import (
    ListenerTemplateUseCommand as ListenersListenerTemplateUseCommand,
)
from consortium.client.commands.listeners_interpreter_commands.listener_update import (
    ListenerUpdateCommand,
)
from consortium.client.commands.use_agent_template_interpreter_commands.agent_template import (
    AgentTemplateCommand as UseAgentTemplateCommand,
)
from consortium.client.commands.use_agent_template_interpreter_commands.agent_template_option import (
    AgentTemplateOptionCommand,
)
from consortium.client.commands.use_agent_template_interpreter_commands.agent_template_reset_option import (
    AgentTemplateResetOptionCommand,
)
from consortium.client.commands.use_agent_template_interpreter_commands.agent_template_set_option import (
    AgentTemplateSetOptionCommand,
)
from consortium.client.commands.use_agent_template_interpreter_commands.agent_template_undo_option import (
    AgentTemplateUndoOptionCommand,
)
from consortium.client.commands.use_agent_template_interpreter_commands.agent_template_unset_option import (
    AgentTemplateUnsetOptionCommand,
)
from consortium.client.commands.use_agent_template_interpreter_commands.agent_template_use import (
    AgentTemplateUseCommand as UseAgentTemplateUseCommand,
)
from consortium.client.commands.use_agent_template_interpreter_commands.generator_create import (
    GeneratorCreateCommand,
)
from consortium.client.commands.use_listener_template_interpreter_commands.listener_create import (
    ListenerCreateCommand,
)
from consortium.client.commands.use_listener_template_interpreter_commands.listener_template import (
    ListenerTemplateCommand as UseListenerTemplateCommand,
)
from consortium.client.commands.use_listener_template_interpreter_commands.listener_template_option import (
    ListenerTemplateOptionCommand,
)
from consortium.client.commands.use_listener_template_interpreter_commands.listener_template_reset_option import (
    ListenerTemplateResetOptionCommand,
)
from consortium.client.commands.use_listener_template_interpreter_commands.listener_template_set_option import (
    ListenerTemplateSetOptionCommand,
)
from consortium.client.commands.use_listener_template_interpreter_commands.listener_template_undo_option import (
    ListenerTemplateUndoOptionCommand,
)
from consortium.client.commands.use_listener_template_interpreter_commands.listener_template_unset_option import (
    ListenerTemplateUnsetOptionCommand,
)
from consortium.client.commands.use_listener_template_interpreter_commands.listener_template_use import (
    ListenerTemplateUseCommand as UseListenerTemplateUseCommand,
)
from consortium.client.models.interpreter_signal_models import (
    ContinueSignal,
    SwitchUseAgentTemplateInterpreterSignal,
    SwitchUseListenerTemplateInterpreterSignal,
)
from consortium.client.models.template_models import TemplateInUse
from consortium.client.ui.console import ClientConsole
from consortium.client.ui.formatters import format_datetime_as_human_readable_str
from consortium.client.ui.options.changes import (
    reset_value,
    set_value,
    unset_value,
)
from tests.client_tests.wire_payloads import wire_payload

pytestmark = pytest.mark.anyio


def _sample_options():
    return {
        "host": {
            "name": "host",
            "option_type": OptionType.SINGLE_VALUE_OPTION,
            "value_type": "str",
            "description": "Target host",
            "required": True,
            "default_value": "127.0.0.1",
        },
        "port": {
            "name": "port",
            "option_type": OptionType.SINGLE_VALUE_OPTION,
            "value_type": "int",
            "description": "Port number",
            "required": True,
            "default_value": 8080,
        },
        "tags": {
            "name": "tags",
            "option_type": OptionType.LIST_VALUE_OPTION,
            "value_type": "str",
            "description": "Tags list",
            "required": False,
            "default_value": ["default"],
        },
        "headers": {
            "name": "headers",
            "option_type": OptionType.DICTIONARY_VALUE_OPTION,
            "value_type": "str",
            "description": "HTTP headers",
            "required": False,
            "default_value": {"X-Init": "1"},
        },
        "mode": {
            "name": "mode",
            "option_type": OptionType.CHOICE_VALUE_OPTION,
            "description": "Mode choice",
            "required": True,
            "available_values": ["fast", "slow"],
            "default_value": "fast",
        },
        "features": {
            "name": "features",
            "option_type": OptionType.TOGGLEABLE_CHOICES_VALUE_OPTION,
            "description": "Toggleable features",
            "required": False,
            "available_values": ["a", "b"],
            "default_value": {"a": True, "b": False},
        },
    }


_AGENT_TEMPLATE_ID = "a1b2c3d4-e5f6-4a7b-8c9d-0e1f2a3b4c5d"
_LISTENER_TEMPLATE_ID = "b2c3d4e5-f6a7-4b8c-9d0e-1f2a3b4c5d6e"
_CURRENT_TEMPLATE_ID = "c3d4e5f6-a7b8-4c9d-8e1f-2a3b4c5d6e7f"
_TARGET_TEMPLATE_ID = "d4e5f6a7-b8c9-4d0e-9f2a-3b4c5d6e7f80"
_RESOURCE_ID = "e5f6a7b8-c9d0-4e1f-8a2b-3c4d5e6f7a81"
_GENERATOR_ID = "f6a7b8c9-d0e1-4f2a-9b3c-4d5e6f7a8b92"


def _agent_template(template_id=_AGENT_TEMPLATE_ID, name="AgentTpl"):
    return _model(
        AgentTemplateModel,
        {
            "agent_template_id": template_id,
            "label": "agent_tpl",
            "name": name,
            "description": "Agent template description",
            "version": "1.0.0",
            "compatible_framework_version": "0.1.0",
            "authors": ["author1"],
            "agent_type": "type_a",
            "compatible_listener_types": ["http"],
            "options": _sample_options(),
        },
    )


def _listener_template(template_id=_LISTENER_TEMPLATE_ID, name="ListenerTpl"):
    return _model(
        ListenerTemplateModel,
        {
            "listener_template_id": template_id,
            "label": "listener_tpl",
            "name": name,
            "description": "Listener template description",
            "version": "1.0.0",
            "compatible_framework_version": "0.1.0",
            "authors": ["author1"],
            "listener_type": "http",
            "compatible_agent_templates": [
                {
                    "agent_template_id": _AGENT_TEMPLATE_ID,
                    "label": "agent_tpl",
                    "name": "AgentTpl",
                }
            ],
            "options": _sample_options(),
        },
    )


def _model(model, fields):
    return model.model_validate(wire_payload(model, **fields))


# The template an interpreter is using, as its commands' context carries it.
def _in_use(template) -> TemplateInUse:
    if isinstance(template, AgentTemplateModel):
        return TemplateInUse.from_agent_template(template)
    return TemplateInUse.from_listener_template(template)


def _context(rest_api, parsed_args: Namespace, **extra):
    return SimpleNamespace(
        client_session=SimpleNamespace(rest_api=rest_api),
        parsed_args=parsed_args,
        repl_state=SimpleNamespace(run_from_resource_file=False),
        **extra,
    )


@pytest.mark.parametrize(
    (
        "cmd_cls",
        "template_factory",
        "context_attr",
        "template_id",
        "rest_method",
    ),
    [
        (
            UseAgentTemplateCommand,
            _agent_template,
            "agent_template",
            _AGENT_TEMPLATE_ID,
            "get_agent_template",
        ),
        (
            UseListenerTemplateCommand,
            _listener_template,
            "listener_template",
            _LISTENER_TEMPLATE_ID,
            "get_listener_template",
        ),
    ],
)
async def test_use_template_command_info_defaults_to_current_template(
    cmd_cls, template_factory, context_attr, template_id, rest_method, capsys
):
    cmd = cmd_cls()
    template = template_factory(template_id=template_id)
    rest_api = SimpleNamespace(**{rest_method: AsyncMock(return_value=template)})

    parsed = cmd.parse_arguments(["info"])
    signal = await cmd.run(
        _context(rest_api, parsed, **{context_attr: _in_use(template)})
    )

    assert isinstance(signal, ContinueSignal)
    getattr(rest_api, rest_method).assert_awaited_once_with(
        **{f"{context_attr}_id": template_id}
    )
    assert template.name in capsys.readouterr().out


async def test_template_list_subcommand_calls_rest_api(capsys):
    agent_tpl = _agent_template()
    listener_tpl = _listener_template()
    rest_api = SimpleNamespace(
        get_all_agent_templates=AsyncMock(return_value=[agent_tpl]),
        get_all_listener_templates=AsyncMock(return_value=[listener_tpl]),
    )

    agent_cmd = GeneratorsAgentTemplateCommand()
    await agent_cmd.run(_context(rest_api, agent_cmd.parse_arguments(["list"])))
    assert "AgentTpl" in capsys.readouterr().out

    listener_cmd = ListenersListenerTemplateCommand()
    await listener_cmd.run(_context(rest_api, listener_cmd.parse_arguments(["list"])))
    assert "ListenerTpl" in capsys.readouterr().out


@pytest.mark.parametrize(
    (
        "standalone_cls",
        "use_cls",
        "template_factory",
        "context_attr",
        "id_key",
        "rest_method",
        "signal_cls",
    ),
    [
        (
            GeneratorsAgentTemplateUseCommand,
            UseAgentTemplateUseCommand,
            _agent_template,
            "agent_template",
            "agent_template_id",
            "get_agent_template",
            SwitchUseAgentTemplateInterpreterSignal,
        ),
        (
            ListenersListenerTemplateUseCommand,
            UseListenerTemplateUseCommand,
            _listener_template,
            "listener_template",
            "listener_template_id",
            "get_listener_template",
            SwitchUseListenerTemplateInterpreterSignal,
        ),
    ],
)
async def test_template_use_switches_and_guards_current_template(
    standalone_cls,
    use_cls,
    template_factory,
    context_attr,
    id_key,
    rest_method,
    signal_cls,
    capsys,
):
    current = _in_use(
        template_factory(template_id=_CURRENT_TEMPLATE_ID, name="Current")
    )
    target = template_factory(template_id=_TARGET_TEMPLATE_ID, name="Target")
    rest_api = SimpleNamespace(
        **{
            rest_method: AsyncMock(return_value=target),
            f"get_all_{context_attr}s": AsyncMock(),
        }
    )

    standalone = standalone_cls()
    sig1 = await standalone.run(
        _context(rest_api, standalone.parse_arguments([_TARGET_TEMPLATE_ID]))
    )
    assert isinstance(sig1, signal_cls)
    assert getattr(sig1, context_attr) is target

    use_cmd = use_cls()
    sig_same = await use_cmd.run(
        _context(
            rest_api,
            use_cmd.parse_arguments([_CURRENT_TEMPLATE_ID]),
            **{context_attr: current},
        )
    )
    assert isinstance(sig_same, ContinueSignal)
    assert "Already using" in capsys.readouterr().out
    assert getattr(rest_api, rest_method).await_count == 1

    sig_other = await use_cmd.run(
        _context(
            rest_api,
            use_cmd.parse_arguments([_TARGET_TEMPLATE_ID]),
            **{context_attr: current},
        )
    )
    assert isinstance(sig_other, signal_cls)
    assert getattr(rest_api, rest_method).await_count == 2


@pytest.mark.parametrize(
    ("option_cls", "template_factory", "context_attr", "expected_title"),
    [
        (
            AgentTemplateOptionCommand,
            _agent_template,
            "agent_template",
            "Agent Template Options",
        ),
        (
            ListenerTemplateOptionCommand,
            _listener_template,
            "listener_template",
            "Listener Template Options",
        ),
    ],
)
async def test_template_option_list_info_and_missing(
    option_cls, template_factory, context_attr, expected_title, capsys
):
    cmd = option_cls()
    template = _in_use(template_factory())
    rest_api = SimpleNamespace()

    await cmd.run(
        _context(rest_api, cmd.parse_arguments(["list"]), **{context_attr: template})
    )
    out = capsys.readouterr().out
    assert expected_title in out
    assert "host" in out

    await cmd.run(
        _context(
            rest_api, cmd.parse_arguments(["info", "host"]), **{context_attr: template}
        )
    )
    out = capsys.readouterr().out
    assert "127.0.0.1" in out

    await cmd.run(
        _context(
            rest_api,
            cmd.parse_arguments(["info", "missing"]),
            **{context_attr: template},
        )
    )
    assert "option not found: 'missing'" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("set_cls", "template_factory", "context_attr"),
    [
        (AgentTemplateSetOptionCommand, _agent_template, "agent_template"),
        (ListenerTemplateSetOptionCommand, _listener_template, "listener_template"),
    ],
)
async def test_template_set_option_updates_value_and_handles_errors(
    set_cls, template_factory, context_attr, capsys
):
    cmd = set_cls()
    template = _in_use(template_factory())
    rest_api = SimpleNamespace()

    await cmd.run(
        _context(
            rest_api,
            cmd.parse_arguments(["port", "9090"]),
            **{context_attr: template},
        )
    )
    assert template.option_values["port"] == 9090
    assert "9090" in capsys.readouterr().out

    await cmd.run(
        _context(
            rest_api,
            cmd.parse_arguments(["host", "123", "-t", "int"]),
            **{context_attr: template},
        )
    )
    assert template.option_values["host"] == 123

    await cmd.run(
        _context(
            rest_api,
            cmd.parse_arguments(["missing", "val"]),
            **{context_attr: template},
        )
    )
    assert "option not found: 'missing'" in capsys.readouterr().out

    await cmd.run(
        _context(
            rest_api,
            cmd.parse_arguments(["port", "not_an_int"]),
            **{context_attr: template},
        )
    )
    assert template.option_values["port"] == 9090
    assert capsys.readouterr().out


@pytest.mark.parametrize(
    ("unset_cls", "template_factory", "context_attr", "expected_kind"),
    [
        (
            AgentTemplateUnsetOptionCommand,
            _agent_template,
            "agent_template",
            "agent template",
        ),
        (
            ListenerTemplateUnsetOptionCommand,
            _listener_template,
            "listener_template",
            "listener template",
        ),
    ],
)
async def test_template_unset_option_handles_all_option_types(
    unset_cls, template_factory, context_attr, expected_kind, capsys
):
    cmd = unset_cls()
    assert f"Name of the {expected_kind} option" in cmd.parser.format_help()
    template = _in_use(template_factory())
    rest_api = SimpleNamespace()

    await cmd.run(
        _context(rest_api, cmd.parse_arguments(["host"]), **{context_attr: template})
    )
    assert template.option_values["host"] is None

    await cmd.run(
        _context(rest_api, cmd.parse_arguments(["mode"]), **{context_attr: template})
    )
    assert template.option_values["mode"] is None

    await cmd.run(
        _context(rest_api, cmd.parse_arguments(["tags"]), **{context_attr: template})
    )
    assert template.option_values["tags"] == []

    await cmd.run(
        _context(rest_api, cmd.parse_arguments(["headers"]), **{context_attr: template})
    )
    assert template.option_values["headers"] == {}

    capsys.readouterr()
    await cmd.run(
        _context(
            rest_api, cmd.parse_arguments(["features"]), **{context_attr: template}
        )
    )
    assert "cannot be unset" in capsys.readouterr().out

    await cmd.run(
        _context(rest_api, cmd.parse_arguments(["missing"]), **{context_attr: template})
    )
    assert "option not found: 'missing'" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("reset_cls", "template_factory", "context_attr"),
    [
        (AgentTemplateResetOptionCommand, _agent_template, "agent_template"),
        (ListenerTemplateResetOptionCommand, _listener_template, "listener_template"),
    ],
)
async def test_template_reset_option_deep_copies_default(
    reset_cls, template_factory, context_attr, capsys
):
    cmd = reset_cls()
    template = _in_use(template_factory())
    rest_api = SimpleNamespace()
    template.option_values["tags"] = ["mutated"]

    await cmd.run(
        _context(rest_api, cmd.parse_arguments(["tags"]), **{context_attr: template})
    )
    assert template.option_values["tags"] == ["default"]
    assert template.option_values["tags"] is not template.options["tags"].default_value
    assert "(default)" in capsys.readouterr().out

    await cmd.run(
        _context(rest_api, cmd.parse_arguments(["missing"]), **{context_attr: template})
    )
    assert "option not found: 'missing'" in capsys.readouterr().out


_RESET_AND_UNDO_COMMANDS = pytest.mark.parametrize(
    ("reset_cls", "undo_cls", "template_factory", "context_attr"),
    [
        (
            AgentTemplateResetOptionCommand,
            AgentTemplateUndoOptionCommand,
            _agent_template,
            "agent_template",
        ),
        (
            ListenerTemplateResetOptionCommand,
            ListenerTemplateUndoOptionCommand,
            _listener_template,
            "listener_template",
        ),
    ],
)


@_RESET_AND_UNDO_COMMANDS
async def test_template_reset_all_asks_first_and_is_undone_in_one_step(
    reset_cls, undo_cls, template_factory, context_attr, monkeypatch, capsys
):
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    reset, undo = reset_cls(), undo_cls()
    template = _in_use(template_factory())
    defaults = dict(template.option_values)
    set_value(template=template, option_name="port", value=1)
    set_value(template=template, option_name="tags", value=["a"])
    changed = dict(template.option_values)

    async def run(command, *arguments):
        parsed_args = command.parse_arguments(list(arguments))
        await command.run(_context(None, parsed_args, **{context_attr: template}))

    with (
        create_pipe_input() as pipe,
        create_app_session(input=pipe, output=DummyOutput()),
    ):
        pipe.send_text("n\n")
        await run(reset, "--all")
        assert template.option_values == changed

        pipe.send_text("y\n")
        await run(reset, "--all")
        assert template.option_values == defaults
        assert template.option_values["tags"] is not (
            template.options["tags"].default_value
        )

        # Nothing is left to reset, so nothing is asked.
        await run(reset, "--all")

    await run(undo)
    assert template.option_values == changed
    await run(undo)
    assert template.option_values == changed | {"tags": defaults["tags"]}
    await run(undo)
    assert template.option_values == defaults
    capsys.readouterr()
    await run(undo)
    assert template.option_values == defaults
    assert "no change to undo" in capsys.readouterr().out


@_RESET_AND_UNDO_COMMANDS
async def test_template_undo_skips_commands_that_changed_nothing(
    reset_cls, undo_cls, template_factory, context_attr
):
    template = _in_use(template_factory())
    set_value(template=template, option_name="port", value=1)
    unset_value(template=template, option_name="mode")
    # Neither of these changes a value.
    set_value(template=template, option_name="port", value=1)
    reset_value(template=template, option_name="host")

    undo = undo_cls()
    context = _context(None, undo.parse_arguments([]), **{context_attr: template})
    await undo.run(context)
    assert (template.option_values["mode"], template.option_values["port"]) == (
        "fast",
        1,
    )
    await undo.run(context)
    assert template.option_values["port"] == 8080


@pytest.mark.parametrize(
    ("from_resource_file", "has_terminal"), [(True, True), (False, False)]
)
async def test_template_reset_all_does_not_ask_when_nobody_can_answer(
    from_resource_file, has_terminal, monkeypatch
):
    monkeypatch.setattr("sys.stdin.isatty", lambda: has_terminal)
    monkeypatch.setattr("sys.stdout.isatty", lambda: has_terminal)
    reset = AgentTemplateResetOptionCommand()
    template = _in_use(_agent_template())
    set_value(template=template, option_name="port", value=1)
    context = _context(None, reset.parse_arguments(["--all"]), agent_template=template)
    context.repl_state.run_from_resource_file = from_resource_file
    # Asking would wait for an answer that never comes.
    with (
        create_pipe_input() as pipe,
        create_app_session(input=pipe, output=DummyOutput()),
    ):
        await asyncio.wait_for(reset.run(context), 5)
    assert template.option_values["port"] == 8080


@pytest.mark.parametrize(
    (
        "create_cls",
        "template_factory",
        "context_attr",
        "create_method",
        "start_method",
        "created_payload",
        "id_key",
    ),
    [
        (
            GeneratorCreateCommand,
            _agent_template,
            "agent_template",
            "create_agent_generator",
            "start_agent_generator",
            _model(
                AgentGeneratorModel, {"agent_generator_id": "gen-1", "name": "GenOne"}
            ),
            "agent_generator_id",
        ),
        (
            ListenerCreateCommand,
            _listener_template,
            "listener_template",
            "create_listener",
            "start_listener",
            _model(ListenerModel, {"listener_id": "lis-1", "name": "LisOne"}),
            "listener_id",
        ),
    ],
)
async def test_template_create_command_starts_unless_no_start(
    create_cls,
    template_factory,
    context_attr,
    create_method,
    start_method,
    created_payload,
    id_key,
    capsys,
):
    cmd = create_cls()
    template = _in_use(template_factory())
    rest_api = SimpleNamespace(
        **{
            create_method: AsyncMock(return_value=created_payload),
            start_method: AsyncMock(return_value=None),
        }
    )

    await cmd.run(
        _context(
            rest_api,
            cmd.parse_arguments(["-n", "Custom", "-d", "Desc"]),
            **{context_attr: template},
        )
    )
    getattr(rest_api, create_method).assert_awaited_once()
    create_kwargs = getattr(rest_api, create_method).call_args.kwargs
    assert create_kwargs["name"] == "Custom"
    assert create_kwargs["description"] == "Desc"
    getattr(rest_api, start_method).assert_awaited_once_with(
        **{id_key: getattr(created_payload, id_key)}
    )
    output = capsys.readouterr().out
    assert output.index("Created ") < output.index("Started ")

    getattr(rest_api, start_method).reset_mock()
    await cmd.run(
        _context(
            rest_api,
            cmd.parse_arguments(["--no-start"]),
            **{context_attr: template},
        )
    )
    getattr(rest_api, start_method).assert_not_awaited()
    output = capsys.readouterr().out
    assert "Created " in output
    assert "Started " not in output

    # A start that fails does not hide what was created.
    getattr(rest_api, start_method).side_effect = RestAPIOperationError(
        status_code=409, code="START_ERROR", message="Port in use.", detail=None
    )
    with pytest.raises(RestAPIOperationError):
        await cmd.run(
            _context(rest_api, cmd.parse_arguments([]), **{context_attr: template})
        )
    assert getattr(created_payload, id_key) in capsys.readouterr().out


@pytest.mark.parametrize(
    (
        "update_cls",
        "get_resource_method",
        "get_template_method",
        "update_method",
        "resource_id_key",
        "template_key",
        "template_id_key",
        "resource_model",
        "template_factory",
    ),
    [
        (
            GeneratorUpdateCommand,
            "get_agent_generator",
            "get_agent_template",
            "update_agent_generator",
            "agent_generator_id",
            "creating_agent_template",
            "agent_template_id",
            AgentGeneratorModel,
            _agent_template,
        ),
        (
            ListenerUpdateCommand,
            "get_listener",
            "get_listener_template",
            "update_listener",
            "listener_id",
            "creating_listener_template",
            "listener_template_id",
            ListenerModel,
            _listener_template,
        ),
    ],
)
async def test_parameter_update_commands_update_and_validate(
    update_cls,
    get_resource_method,
    get_template_method,
    update_method,
    resource_id_key,
    template_key,
    template_id_key,
    resource_model,
    template_factory,
    capsys,
):
    cmd = update_cls()
    rest_api = SimpleNamespace(
        **{
            get_resource_method: AsyncMock(
                return_value=_model(
                    resource_model,
                    {template_key: {template_id_key: _CURRENT_TEMPLATE_ID}},
                )
            ),
            get_template_method: AsyncMock(
                return_value=template_factory(template_id=_CURRENT_TEMPLATE_ID)
            ),
            update_method: AsyncMock(
                return_value=_model(resource_model, {resource_id_key: _RESOURCE_ID})
            ),
            f"get_all_{resource_id_key.removesuffix('_id')}s": AsyncMock(),
        }
    )

    await cmd.run(
        _context(rest_api, cmd.parse_arguments([_RESOURCE_ID, "port", "4444"]))
    )
    getattr(rest_api, update_method).assert_awaited_once_with(
        **{
            resource_id_key: _RESOURCE_ID,
            "parameters": {"port": 4444},
        }
    )
    assert "Updated" in capsys.readouterr().out

    getattr(rest_api, update_method).reset_mock()
    await cmd.run(
        _context(rest_api, cmd.parse_arguments([_RESOURCE_ID, "unknown", "x"]))
    )
    getattr(rest_api, update_method).assert_not_awaited()
    assert "parameter not found: 'unknown'" in capsys.readouterr().out

    await cmd.run(
        _context(rest_api, cmd.parse_arguments([_RESOURCE_ID, "port", "bad_int"]))
    )
    getattr(rest_api, update_method).assert_not_awaited()
    assert capsys.readouterr().out


@pytest.mark.parametrize(
    "parent_cls",
    [
        GeneratorsAgentTemplateCommand,
        UseAgentTemplateCommand,
        GeneratorsAgentTemplateUseCommand,
        AgentTemplateOptionCommand,
        AgentTemplateSetOptionCommand,
        AgentTemplateUnsetOptionCommand,
        AgentTemplateResetOptionCommand,
        GeneratorCreateCommand,
        GeneratorUpdateCommand,
    ],
)
def test_subclassing_preserves_inherited_custom_description_and_epilog(parent_cls):
    class CustomCommand(parent_cls):
        description = "Custom parent description"
        epilog = "Custom parent epilog"

    class ChildCommand(CustomCommand):
        pass

    child = ChildCommand()
    assert child.description == "Custom parent description"
    assert child.epilog == "Custom parent epilog"
    assert child.parser.description == "Custom parent description"
    assert child.parser.epilog == "Custom parent epilog"


async def test_option_list_and_info_render_backslashes_and_emoji_shortcodes_literally(
    monkeypatch,
):
    capture = ClientConsole(
        emoji=False,
        file=StringIO(),
        record=True,
        width=200,
        height=50,
        force_terminal=True,
        color_system="truecolor",
        legacy_windows=False,
    )
    monkeypatch.setattr(option_rendering_module, "console", capture)

    options = _sample_options()
    options["output_dir"] = {
        "name": "output_dir",
        "option_type": OptionType.SINGLE_VALUE_OPTION,
        "value_type": "str",
        "description": "Path with :smile: and [/][bold red]tag[/]",
        "required": True,
        "default_value": "C:\\Temp\\",
    }
    template = _agent_template()
    template = _in_use(
        template.model_copy(
            update={"options": _model(AgentTemplateModel, {"options": options}).options}
        )
    )
    cmd = AgentTemplateOptionCommand()
    rest_api = AsyncMock()

    await cmd.run(
        _context(rest_api, cmd.parse_arguments(["list"]), agent_template=template)
    )
    await cmd.run(
        _context(
            rest_api,
            cmd.parse_arguments(["info", "output_dir"]),
            agent_template=template,
        )
    )

    output = capture.export_text()
    assert "C:\\Temp\\" in output
    assert "C:\\Temp\\\\" not in output
    assert "Path with :smile: and [/][bold red]tag[/]" in output
    assert "😄" not in output


def _make_agent_generator(
    *,
    build_steps: list[dict],
    status: dict | None = None,
) -> AgentGeneratorModel:
    return _model(
        AgentGeneratorModel,
        {
            "agent_generator_id": "gen-1",
            "name": "TestGenerator",
            "description": "Builds test agents",
            "agent_type": "TestAgent",
            "compatible_listener_types": ["HTTP"],
            "status": status or {"state": "INITIALIZED", "error": None},
            "datetime_created": "2026-11-25T00:00:00+00:00",
            "agent_generator_build_steps": build_steps,
            "parameters": {"host": "127.0.0.1"},
            "creating_agent_template": {
                "name": "TestTemplate",
                "agent_template_id": _CURRENT_TEMPLATE_ID,
            },
            "event_log": {"total_count": 0, "entries": []},
        },
    )


def _generator_info_context(
    rest_api: SimpleNamespace,
    *,
    agent_generator_id: str = _GENERATOR_ID,
    limit: int | None = None,
    offset: int | None = None,
) -> SimpleNamespace:
    return SimpleNamespace(
        parsed_args=SimpleNamespace(
            agent_generator_id=[agent_generator_id],
            limit=limit,
            offset=offset,
        ),
        client_session=SimpleNamespace(rest_api=rest_api),
    )


async def test_generator_info_handles_empty_build_steps(monkeypatch):
    import consortium.client.commands.generators_interpreter_commands.generator_info as generator_info_module
    from consortium.client.commands.generators_interpreter_commands.generator_info import (
        GeneratorInfoCommand,
    )

    rest_api = SimpleNamespace(
        get_all_agent_generators=AsyncMock(),
        get_agent_generator=AsyncMock(
            return_value=_make_agent_generator(build_steps=[])
        ),
    )
    console = Console(file=StringIO(), width=120, record=True)
    monkeypatch.setattr(generator_info_module, "console", console)

    signal = await GeneratorInfoCommand().run(_generator_info_context(rest_api))

    output = console.export_text()
    assert isinstance(signal, ContinueSignal)
    assert "Agent Generator Information" in output
    assert "Agent Generator Build Steps Information" in output
    assert "Agent Generator Event Log" in output
    assert "Agent Generator Build Step Errors" not in output
    assert "0s" in output
    rest_api.get_agent_generator.assert_awaited_once_with(
        agent_generator_id=_GENERATOR_ID,
        limit=None,
        offset=None,
    )


@pytest.mark.parametrize(
    "first_datetime_started",
    [None, "2026-11-25T00:05:00+00:00"],
)
async def test_generator_info_formats_elapsed_time_and_forwards_pagination(
    monkeypatch, first_datetime_started
):
    import consortium.client.commands.generators_interpreter_commands.generator_info as generator_info_module
    from consortium.client.commands.generators_interpreter_commands.generator_info import (
        GeneratorInfoCommand,
    )

    build_steps = [
        {
            "name": "Prepare",
            "description": "Prepare build environment",
            "status": {"state": "COMPLETED", "error": None},
            "datetime_started": first_datetime_started,
            "time_elapsed_in_seconds": 60,
        },
        {
            "name": "Compile",
            "description": "Compile payload",
            "status": {"state": "COMPLETED", "error": None},
            "datetime_started": "2026-11-25T00:06:00+00:00",
            "time_elapsed_in_seconds": 60,
        },
    ]
    rest_api = SimpleNamespace(
        get_all_agent_generators=AsyncMock(),
        get_agent_generator=AsyncMock(
            return_value=_make_agent_generator(
                build_steps=build_steps,
                status={"state": "COMPLETED", "error": None},
            )
        ),
    )
    console = Console(file=StringIO(), width=120, record=True)
    monkeypatch.setattr(generator_info_module, "console", console)

    signal = await GeneratorInfoCommand().run(
        _generator_info_context(rest_api, limit=20, offset=-5)
    )

    output = console.export_text()
    assert isinstance(signal, ContinueSignal)
    assert "Total Build Time Elapsed" in output
    assert "2m" in output
    started = format_datetime_as_human_readable_str("2026-11-25T00:05:00+00:00")
    assert (started in output) is (first_datetime_started is not None)
    rest_api.get_agent_generator.assert_awaited_once_with(
        agent_generator_id=_GENERATOR_ID,
        limit=20,
        offset=-5,
    )


async def test_generator_info_renders_build_step_errors_panel(monkeypatch):
    import consortium.client.commands.generators_interpreter_commands.generator_info as generator_info_module
    from consortium.client.commands.generators_interpreter_commands.generator_info import (
        GeneratorInfoCommand,
    )

    build_steps = [
        {
            "name": "Prepare",
            "description": "Prepare build environment",
            "status": {"state": "COMPLETED", "error": None},
            "datetime_started": "2026-11-25T00:05:00+00:00",
            "time_elapsed_in_seconds": 10,
        },
        {
            "name": "Compile",
            "description": "Compile payload",
            "status": {
                "state": "ERRORED",
                "error": {"message": "Compiler failed with exit code 1"},
            },
            "datetime_started": "2026-11-25T00:05:10+00:00",
            "time_elapsed_in_seconds": 5,
        },
    ]
    rest_api = SimpleNamespace(
        get_all_agent_generators=AsyncMock(),
        get_agent_generator=AsyncMock(
            return_value=_make_agent_generator(
                build_steps=build_steps,
                status={"state": "ERRORED", "error": {"message": "Build step failed"}},
            )
        ),
    )
    console = Console(file=StringIO(), width=120, record=True)
    monkeypatch.setattr(generator_info_module, "console", console)

    signal = await GeneratorInfoCommand().run(_generator_info_context(rest_api))

    output = console.export_text()
    assert isinstance(signal, ContinueSignal)
    assert "Agent Generator Build Step Errors" in output
    assert "(#2) Compile:" in output
    assert "Compiler failed with exit code 1" in output
