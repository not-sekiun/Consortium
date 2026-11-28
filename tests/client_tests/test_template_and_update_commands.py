from __future__ import annotations

from argparse import Namespace
from io import StringIO
from types import SimpleNamespace
from typing import get_args
from unittest.mock import AsyncMock

import pytest
from rich.console import Console

import consortium.client.commands.base_commands.base_template_commands as base_template_commands_module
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
from consortium.client.commands.use_listener_template_interpreter_commands.listener_template_unset_option import (
    ListenerTemplateUnsetOptionCommand,
)
from consortium.client.commands.use_listener_template_interpreter_commands.listener_template_use import (
    ListenerTemplateUseCommand as UseListenerTemplateUseCommand,
)
from consortium.client.models.context_models import (
    UseAgentTemplateContext,
    UseListenerTemplateContext,
)
from consortium.client.models.interpreter_signal_models import (
    ContinueSignal,
    SwitchUseAgentTemplateInterpreterSignal,
    SwitchUseListenerTemplateInterpreterSignal,
)
from consortium.client.utils.options_utils import OptionType

pytestmark = pytest.mark.anyio


@pytest.fixture(scope="session")
def anyio_backend():
    return "asyncio"


def _sample_options():
    return {
        "host": {
            "name": "host",
            "option_type": OptionType.SINGLE_VALUE_OPTION,
            "value_type": "str",
            "description": "Target host",
            "required": True,
            "default_value": "127.0.0.1",
            "value": "127.0.0.1",
        },
        "port": {
            "name": "port",
            "option_type": OptionType.SINGLE_VALUE_OPTION,
            "value_type": "int",
            "description": "Port number",
            "required": True,
            "default_value": 8080,
            "value": 8080,
        },
        "tags": {
            "name": "tags",
            "option_type": OptionType.LIST_VALUE_OPTION,
            "value_type": "str",
            "description": "Tags list",
            "required": False,
            "default_value": ["default"],
            "value": ["a", "b"],
        },
        "headers": {
            "name": "headers",
            "option_type": OptionType.DICTIONARY_VALUE_OPTION,
            "value_type": "str",
            "description": "HTTP headers",
            "required": False,
            "default_value": {"X-Init": "1"},
            "value": {"X-Test": "2"},
        },
        "mode": {
            "name": "mode",
            "option_type": OptionType.CHOICE_VALUE_OPTION,
            "value_type": "str",
            "description": "Mode choice",
            "required": True,
            "available_values": ["fast", "slow"],
            "default_value": "fast",
            "value": "fast",
        },
        "features": {
            "name": "features",
            "option_type": OptionType.TOGGLEABLE_CHOICES_VALUE_OPTION,
            "value_type": None,
            "description": "Toggleable features",
            "required": False,
            "available_values": ["a", "b"],
            "default_value": {"a": True, "b": False},
            "value": {"a": True, "b": False},
        },
    }


def _agent_template(template_id="at-1", name="AgentTpl"):
    return {
        "agent_template_id": template_id,
        "label": "agent_tpl",
        "name": name,
        "description": "Agent template description",
        "version": "1.0.0",
        "compatible_framework_version": "0.1.0",
        "authors": ["author1"],
        "agent_type": {"name": "type_a"},
        "compatible_listener_types": ["http"],
        "options": _sample_options(),
    }


def _listener_template(template_id="lt-1", name="ListenerTpl"):
    return {
        "listener_template_id": template_id,
        "label": "listener_tpl",
        "name": name,
        "description": "Listener template description",
        "version": "1.0.0",
        "compatible_framework_version": "0.1.0",
        "authors": ["author1"],
        "listener_type": {
            "name": "http",
            "registered_compatible_agent_types": ["type_a"],
        },
        "options": _sample_options(),
    }


def _context(rest_api, parsed_args: Namespace, **extra):
    return SimpleNamespace(
        client_session=SimpleNamespace(rest_api=rest_api),
        parsed_args=parsed_args,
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
            "at-1",
            "get_agent_template_by_agent_template_id",
        ),
        (
            UseListenerTemplateCommand,
            _listener_template,
            "listener_template",
            "lt-1",
            "get_listener_template_by_listener_template_id",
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
    signal = await cmd.run(_context(rest_api, parsed, **{context_attr: template}))

    assert isinstance(signal, ContinueSignal)
    getattr(rest_api, rest_method).assert_awaited_once_with(
        **{f"{context_attr}_id": template_id}
    )
    assert template["name"] in capsys.readouterr().out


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


def test_template_epilogs_differ_for_use_context():
    standalone = GeneratorsAgentTemplateCommand()
    scoped = UseAgentTemplateCommand()
    assert "template info\n" not in standalone.epilog
    assert "template info\n" in scoped.epilog
    assert (
        "template info  #"
        in scoped.parser._subparsers._group_actions[0].choices["info"].epilog
    )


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
            "get_agent_template_by_agent_template_id",
            SwitchUseAgentTemplateInterpreterSignal,
        ),
        (
            ListenersListenerTemplateUseCommand,
            UseListenerTemplateUseCommand,
            _listener_template,
            "listener_template",
            "listener_template_id",
            "get_listener_template_by_listener_template_id",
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
    current = template_factory(template_id="tpl-1", name="Current")
    target = template_factory(template_id="tpl-2", name="Target")
    rest_api = SimpleNamespace(**{rest_method: AsyncMock(return_value=target)})

    standalone = standalone_cls()
    sig1 = await standalone.run(
        _context(rest_api, standalone.parse_arguments(["tpl-2"]))
    )
    assert isinstance(sig1, signal_cls)
    assert getattr(sig1, context_attr) is target

    use_cmd = use_cls()
    sig_same = await use_cmd.run(
        _context(
            rest_api,
            use_cmd.parse_arguments(["tpl-1"]),
            **{context_attr: current},
        )
    )
    assert isinstance(sig_same, ContinueSignal)
    assert "Already using" in capsys.readouterr().out
    assert getattr(rest_api, rest_method).await_count == 1

    sig_other = await use_cmd.run(
        _context(
            rest_api,
            use_cmd.parse_arguments(["tpl-2"]),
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
    template = template_factory()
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
    template = template_factory()
    rest_api = SimpleNamespace()

    await cmd.run(
        _context(
            rest_api,
            cmd.parse_arguments(["port", "9090"]),
            **{context_attr: template},
        )
    )
    assert template["options"]["port"]["value"] == 9090
    assert "9090" in capsys.readouterr().out

    await cmd.run(
        _context(
            rest_api,
            cmd.parse_arguments(["host", "123", "-t", "int"]),
            **{context_attr: template},
        )
    )
    assert template["options"]["host"]["value"] == 123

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
    assert template["options"]["port"]["value"] == 9090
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
    template = template_factory()
    rest_api = SimpleNamespace()

    await cmd.run(
        _context(rest_api, cmd.parse_arguments(["host"]), **{context_attr: template})
    )
    assert template["options"]["host"]["value"] is None

    await cmd.run(
        _context(rest_api, cmd.parse_arguments(["mode"]), **{context_attr: template})
    )
    assert template["options"]["mode"]["value"] is None

    await cmd.run(
        _context(rest_api, cmd.parse_arguments(["tags"]), **{context_attr: template})
    )
    assert template["options"]["tags"]["value"] == []

    await cmd.run(
        _context(rest_api, cmd.parse_arguments(["headers"]), **{context_attr: template})
    )
    assert template["options"]["headers"]["value"] == {}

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
    template = template_factory()
    rest_api = SimpleNamespace()
    template["options"]["tags"]["value"] = ["mutated"]

    await cmd.run(
        _context(rest_api, cmd.parse_arguments(["tags"]), **{context_attr: template})
    )
    assert template["options"]["tags"]["value"] == ["default"]
    assert (
        template["options"]["tags"]["value"]
        is not template["options"]["tags"]["default_value"]
    )
    assert "Reset" in capsys.readouterr().out

    await cmd.run(
        _context(rest_api, cmd.parse_arguments(["missing"]), **{context_attr: template})
    )
    assert "option not found: 'missing'" in capsys.readouterr().out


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
            "create_agent_generator_through_agent_template_by_agent_template_id",
            "start_agent_generator_by_agent_generator_id",
            {"agent_generator_id": "gen-1", "name": "GenOne"},
            "agent_generator_id",
        ),
        (
            ListenerCreateCommand,
            _listener_template,
            "listener_template",
            "create_listener_through_listener_template_by_listener_template_id",
            "start_listener_by_listener_id",
            {"listener_id": "lis-1", "name": "LisOne"},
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
    template = template_factory()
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
        **{id_key: created_payload[id_key]}
    )
    assert "Created and started" in capsys.readouterr().out

    getattr(rest_api, start_method).reset_mock()
    await cmd.run(
        _context(
            rest_api,
            cmd.parse_arguments(["--no-start"]),
            **{context_attr: template},
        )
    )
    getattr(rest_api, start_method).assert_not_awaited()
    assert "Created " in capsys.readouterr().out


@pytest.mark.parametrize(
    (
        "update_cls",
        "get_resource_method",
        "get_template_method",
        "update_method",
        "resource_id_key",
        "template_key",
        "template_id_key",
        "update_attrs_key",
    ),
    [
        (
            GeneratorUpdateCommand,
            "get_agent_generator_by_agent_generator_id",
            "get_agent_template_by_agent_template_id",
            "update_agent_generator_by_agent_generator_id",
            "agent_generator_id",
            "creating_agent_template",
            "agent_template_id",
            "new_agent_generator_attributes",
        ),
        (
            ListenerUpdateCommand,
            "get_listener_by_listener_id",
            "get_listener_template_by_listener_template_id",
            "update_listener_by_listener_id",
            "listener_id",
            "creating_listener_template",
            "listener_template_id",
            "new_listener_attributes",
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
    update_attrs_key,
    capsys,
):
    cmd = update_cls()
    rest_api = SimpleNamespace(
        **{
            get_resource_method: AsyncMock(
                return_value={template_key: {template_id_key: "tpl-1"}}
            ),
            get_template_method: AsyncMock(return_value={"options": _sample_options()}),
            update_method: AsyncMock(return_value={}),
        }
    )

    await cmd.run(_context(rest_api, cmd.parse_arguments(["res-1", "port", "4444"])))
    getattr(rest_api, update_method).assert_awaited_once_with(
        **{
            resource_id_key: "res-1",
            update_attrs_key: {"parameters": {"port": 4444}},
        }
    )
    assert "Updated" in capsys.readouterr().out

    getattr(rest_api, update_method).reset_mock()
    await cmd.run(_context(rest_api, cmd.parse_arguments(["res-1", "unknown", "x"])))
    getattr(rest_api, update_method).assert_not_awaited()
    assert "parameter not found: 'unknown'" in capsys.readouterr().out

    await cmd.run(_context(rest_api, cmd.parse_arguments(["res-1", "port", "bad_int"])))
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


@pytest.mark.parametrize(
    ("command_cls", "expected_context"),
    [
        (UseAgentTemplateCommand, UseAgentTemplateContext),
        (UseAgentTemplateUseCommand, UseAgentTemplateContext),
        (UseListenerTemplateCommand, UseListenerTemplateContext),
        (UseListenerTemplateUseCommand, UseListenerTemplateContext),
    ],
)
def test_scoped_template_and_use_commands_specialize_context_type(
    command_cls, expected_context
):
    assert get_args(command_cls.__orig_bases__[0]) == (expected_context,)


async def test_option_list_and_info_render_backslashes_and_emoji_shortcodes_literally(
    monkeypatch,
):
    capture = Console(
        file=StringIO(),
        record=True,
        width=200,
        height=50,
        force_terminal=True,
        color_system="truecolor",
        legacy_windows=False,
    )
    monkeypatch.setattr(base_template_commands_module, "console", capture)

    template = _agent_template()
    template["options"]["output_dir"] = {
        "name": "output_dir",
        "option_type": OptionType.SINGLE_VALUE_OPTION,
        "value_type": "str",
        "description": "Path with :smile: and [/][bold red]tag[/]",
        "required": True,
        "default_value": "C:\\Temp\\",
        "value": "C:\\Temp\\",
    }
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
