import pathlib
import shutil
import uuid
from types import SimpleNamespace

import pytest

from consortium.framework.framework_exceptions.extensions_framework_exceptions import (
    InvalidExtensionConfigurationParameterTypeError,
)
from consortium.framework.service_exceptions.agent_handlers_service_exceptions import (
    UndeclaredAgentHandlerError,
)
from consortium.framework.service_exceptions.agent_templates_service_exceptions import (
    AgentTemplateIDNotFoundError,
)
from consortium.framework.service_exceptions.extensions_service_exceptions import (
    ExtensionDependencyNotFoundError,
    ExtensionHasDependentsError,
)
from consortium.framework.service_exceptions.listener_templates_service_exceptions import (
    ListenerTemplateIDNotFoundError,
)
from consortium.server.models.server_models import ExtensionTimeoutsConfigModel
from consortium.server.services.agent_templates_service import AgentTemplatesService
from consortium.server.services.extensions.extension_registry import (
    ExtensionRegistry,
)
from consortium.server.services.extensions.extensions_service import ExtensionsService
from consortium.server.services.extensions.kinds.agent_handler_kind import (
    AgentHandlerKind,
)
from consortium.server.services.extensions.kinds.agent_template_kind import (
    AgentTemplateKind,
)
from consortium.server.services.extensions.kinds.listener_template_kind import (
    ListenerTemplateKind,
)
from consortium.server.services.listener_templates_service import (
    ListenerTemplatesService,
)
from consortium.server.services.release_service import ReleaseService
from tests.extension_services_helpers import make_extension_services
from tests.services_tests.conftest import make_app_service
from tests.services_tests.mocks.paths_service import make_mock_paths_service

pytestmark = pytest.mark.anyio

_CONSORTIUM_ROOT = pathlib.Path(__file__).parents[2]
_API_MOCKS = _CONSORTIUM_ROOT / "tests" / "api_tests" / "mocks"
_AGENT_TYPE = "mock_alpha"
_AGENT_LABEL = "consortium.agents.mock_1"
_SECOND_AGENT_LABEL = "consortium.agents.mock_2"
_HANDLER_LABEL = "consortium.handlers.mock_1"
_LISTENER_TYPE = "mock_consortium_1"

# The agent and listener templates services wired as the server wires them: views over one
# registry, loaded by one extensions service. The templates, and the handler of the
# agent's type, are copies of the API suite's mocks written into a temporary root, so each
# test imports fresh classes, and the agent's template is edited to declare the listener's
# type compatible.


@pytest.fixture
def c2(extension_directory):
    agent_directory = extension_directory / "agent"
    handler_directory = extension_directory / "handler"
    listener_directory = extension_directory / "listener"
    shutil.copytree(_API_MOCKS / "mock_agent_1", agent_directory)
    shutil.copytree(_API_MOCKS / "mock_handler_1", handler_directory)
    shutil.copytree(_API_MOCKS / "mock_listener_1", listener_directory)
    template = agent_directory / "agent_template.py"
    source = template.read_text(encoding="utf-8")
    assert "compatible_listener_types = set()" in source
    template.write_text(
        source.replace(
            "compatible_listener_types = set()",
            f"compatible_listener_types = {{{_LISTENER_TYPE!r}}}",
        ),
        encoding="utf-8",
    )

    paths_service = make_mock_paths_service(
        consortium_root=extension_directory.parent,
        extensions_directory=extension_directory,
    )
    registry = ExtensionRegistry()
    handler_kind = AgentHandlerKind()
    agent_kind = AgentTemplateKind(
        extension_registry=registry,
        agent_handler_kind=handler_kind,
    )
    listener_kind = ListenerTemplateKind()
    extensions_service = ExtensionsService(
        kinds=[listener_kind, handler_kind, agent_kind],
        registry=registry,
        release_service=ReleaseService(
            release_json_file=_CONSORTIUM_ROOT / "data" / "release.json"
        ),
        paths_service=paths_service,
        app_service=make_app_service(),
        get_extension_services=lambda extension_label: extension_services,
        extensions_directory=extension_directory,
        extension_timeouts=ExtensionTimeoutsConfigModel(),
    )
    agent_templates_service = AgentTemplatesService(
        extension_registry=registry,
        agent_template_kind=agent_kind,
    )
    extension_services = make_extension_services(
        agent_templates=agent_templates_service,
        # A listener lists its connected agents when serialized; there are none here.
        agents=SimpleNamespace(get_all=lambda **_: []),
    )
    return SimpleNamespace(
        agents=agent_templates_service,
        listeners=ListenerTemplatesService(
            extension_registry=registry,
            listener_template_kind=listener_kind,
        ),
        extensions=extensions_service,
        agent_kind=agent_kind,
        listener_kind=listener_kind,
        root=extension_directory,
        agent_directory=agent_directory,
        handler_directory=handler_directory,
        listener_directory=listener_directory,
    )


async def _load_handler(c2):
    return await c2.extensions.load_from_directory(directory=c2.handler_directory)


# Needs the handler to be loaded.
async def _load_agent(c2):
    return await c2.extensions.load_from_directory(
        directory=c2.agent_directory, kind=c2.agent_kind
    )


async def _load_listener(c2):
    return await c2.extensions.load_from_directory(
        directory=c2.listener_directory, kind=c2.listener_kind
    )


def _compatible_agent_templates(c2) -> list:
    return c2.agents.get_all_by_compatible_listener_type(listener_type=_LISTENER_TYPE)


@pytest.mark.parametrize("listener_first", [True, False], ids=["listener", "agent"])
async def test_compatibility_holds_whichever_template_loads_first(c2, listener_first):
    await _load_handler(c2)
    loads = [_load_listener, _load_agent]
    for load in loads if listener_first else reversed(loads):
        await load(c2)

    (agent_template,) = c2.agents.get_all()
    (listener_template,) = c2.listeners.get_all()
    assert _compatible_agent_templates(c2) == [agent_template]
    assert listener_template.to_json()["compatible_agent_templates"] == [
        agent_template.to_json_reference()
    ]


@pytest.mark.parametrize("kind", ["agent", "listener"])
async def test_a_reloaded_template_keeps_its_compatibility(c2, kind):
    await _load_handler(c2)
    agent = await _load_agent(c2)
    listener = await _load_listener(c2)

    if kind == "agent":
        reloaded = await c2.extensions.reload(label=agent.label)
        assert c2.agents.get_all() == [reloaded]
    else:
        reloaded = await c2.extensions.reload(label=listener.label)
        assert c2.listeners.get_all() == [reloaded]

    (agent_template,) = c2.agents.get_all()
    (listener_template,) = c2.listeners.get_all()
    assert listener_template.to_json()["compatible_agent_templates"] == [
        agent_template.to_json_reference()
    ]


async def test_compatible_agent_templates_on_the_wire_follow_agent_template_loads(c2):
    template = await _load_listener(c2)
    listener = template.create_listener(
        parameters={
            name: option.default_value for name, option in template.options.items()
        }
    )

    def wire_compatible_agent_templates() -> list:
        return [
            template.to_json()["compatible_agent_templates"],
            listener.to_json()["compatible_agent_templates"],
        ]

    assert template.to_json()["listener_type"] == _LISTENER_TYPE
    assert listener.to_json()["listener_type"] == _LISTENER_TYPE
    assert wire_compatible_agent_templates() == [[], []]

    await _load_handler(c2)
    agent = await _load_agent(c2)
    # An agent template that does not declare the listener type is not listed.
    await _load_second_agent(c2)
    assert wire_compatible_agent_templates() == [[agent.to_json_reference()]] * 2

    await c2.extensions.unload(label=agent.label)
    assert wire_compatible_agent_templates() == [[], []]


async def test_unloaded_templates_are_gone(c2):
    await _load_handler(c2)
    agent = await _load_agent(c2)
    listener = await _load_listener(c2)
    assert c2.agents.get(agent_template_id=agent.agent_template_id) is agent

    await c2.extensions.unload(label=agent.label)
    await c2.extensions.unload(label=listener.label)

    assert c2.agents.get_all() == []
    assert c2.listeners.get_all() == []
    with pytest.raises(AgentTemplateIDNotFoundError):
        c2.agents.get(agent_template_id=agent.agent_template_id)
    with pytest.raises(ListenerTemplateIDNotFoundError):
        c2.listeners.get(listener_template_id=listener.listener_template_id)


# A second agent profile, copied from the API suite's other mock agent. By default it
# shares the first agent's type and handler; `agent_type` is written into its template as
# given, and `dependencies` and `label` replace the ones it declares.
def _write_second_agent(
    c2,
    agent_type: object = _AGENT_TYPE,
    dependencies: tuple[str, ...] = (_HANDLER_LABEL,),
    directory_name: str = "second_agent",
    label: str = _SECOND_AGENT_LABEL,
) -> pathlib.Path:
    directory = c2.root / directory_name
    shutil.copytree(_API_MOCKS / "mock_agent_2", directory)
    template = directory / "agent_template.py"
    source = template.read_text(encoding="utf-8")
    for declared, replacement in (
        (f'label = "{_SECOND_AGENT_LABEL}"', f"label = {label!r}"),
        ('agent_type = "mock_beta"', f"agent_type = {agent_type!r}"),
        (
            'extension_dependencies = {"consortium.handlers.mock_2"}',
            f"extension_dependencies = set({dependencies!r})",
        ),
    ):
        assert source.count(declared) == 1
        source = source.replace(declared, replacement)
    template.write_text(source, encoding="utf-8")
    return directory


async def _load_second_agent(c2, **replacements):
    return await c2.extensions.load_from_directory(
        directory=_write_second_agent(c2, **replacements),
        kind=c2.agent_kind,
    )


def _loaded_labels(c2) -> list[str]:
    return sorted(template.label for template in c2.agents.get_all())


async def test_a_handler_stays_loaded_while_templates_of_its_agent_type_are(c2):
    handler = await _load_handler(c2)
    agent = await _load_agent(c2)
    second = await _load_second_agent(c2)
    assert c2.agents.get_all() == [agent, second]

    for change in (c2.extensions.reload, c2.extensions.unload):
        with pytest.raises(ExtensionHasDependentsError):
            await change(label=handler.label)

    # Once no template needs it, it reloads, and the templates load again over it.
    await c2.extensions.unload(label=second.label)
    await c2.extensions.unload(label=agent.label)
    await c2.extensions.reload(label=handler.label)
    reloaded = await _load_agent(c2)
    assert c2.agents.get_all() == [reloaded]


@pytest.mark.parametrize(
    ("agent_type", "dependencies", "error"),
    [
        ("missing_type", (_HANDLER_LABEL,), UndeclaredAgentHandlerError),
        (_AGENT_TYPE, (), UndeclaredAgentHandlerError),
        (_AGENT_TYPE, (_AGENT_LABEL,), UndeclaredAgentHandlerError),
        (42, (_HANDLER_LABEL,), InvalidExtensionConfigurationParameterTypeError),
    ],
    ids=[
        "handler of another agent type",
        "undeclared handler",
        "dependency on an agent of the same type",
        "agent type of the wrong type",
    ],
)
async def test_a_template_that_does_not_depend_on_its_handler_is_refused(
    c2, agent_type, dependencies, error
):
    await _load_handler(c2)
    agent = await _load_agent(c2)

    with pytest.raises(error):
        await _load_second_agent(c2, agent_type=agent_type, dependencies=dependencies)

    assert c2.agents.get_all() == [agent]


async def test_a_template_loaded_before_its_handler_is_refused_until_it_loads(c2):
    with pytest.raises(ExtensionDependencyNotFoundError):
        await _load_agent(c2)
    assert c2.agents.get_all() == []

    await _load_handler(c2)
    agent = await _load_agent(c2)

    assert c2.agents.get_all() == [agent]


@pytest.mark.parametrize(
    "replacements",
    [
        {"agent_type": "missing_type"},
        {"dependencies": (_HANDLER_LABEL, "consortium.agents.missing")},
    ],
    ids=["refused agent type", "missing dependency"],
)
async def test_a_refused_template_does_not_stop_the_framework_load(c2, replacements):
    # Found before "agent", so "agent" only loads if the framework load carries on.
    _write_second_agent(c2, directory_name="a_bad_agent", **replacements)

    await c2.extensions.load_all()

    assert _loaded_labels(c2) == [_AGENT_LABEL]


async def test_the_framework_load_uses_an_already_loaded_handler(c2):
    await _load_handler(c2)
    # Removed after loading, so the framework load finds only the agent and its
    # dependency is met by the loaded handler alone.
    shutil.rmtree(c2.handler_directory)

    await c2.extensions.load_all()

    assert _loaded_labels(c2) == [_AGENT_LABEL]


async def test_a_dependency_cycle_skips_only_the_templates_in_it(c2):
    third_label = "consortium.agents.mock_3"
    _write_second_agent(c2, dependencies=(_HANDLER_LABEL, third_label))
    _write_second_agent(
        c2,
        dependencies=(_HANDLER_LABEL, _SECOND_AGENT_LABEL),
        directory_name="third_agent",
        label=third_label,
    )

    await c2.extensions.load_all()

    assert _loaded_labels(c2) == [_AGENT_LABEL]


async def test_a_template_that_depends_on_itself_does_not_stop_the_framework_load(c2):
    _write_second_agent(c2, dependencies=(_HANDLER_LABEL, _SECOND_AGENT_LABEL))

    await c2.extensions.load_all()

    assert _loaded_labels(c2) == [_AGENT_LABEL]


async def test_templates_sharing_a_label_are_all_skipped_by_the_framework_load(c2):
    _write_second_agent(c2, directory_name="first_copy")
    _write_second_agent(c2, directory_name="second_copy")

    await c2.extensions.load_all()

    assert _loaded_labels(c2) == [_AGENT_LABEL]


# Remote templates are listed like those of extensions, and need no loading.
async def test_agent_template_list_filters_searches_and_sorts_by_its_fields():
    service = AgentTemplatesService(
        extension_registry=ExtensionRegistry(),
        agent_template_kind=AgentTemplateKind(
            extension_registry=ExtensionRegistry(),
            agent_handler_kind=AgentHandlerKind(),
        ),
    )
    first, second = (
        SimpleNamespace(
            agent_template_id=uuid.uuid4(),
            label=template_label,
            name=name,
            description=description,
            agent_type=agent_type,
        )
        for template_label, name, description, agent_type in (
            ("test.b", "alpha", "second template", "mock_beta"),
            ("test.a", "zulu", "first template", "mock_alpha"),
        )
    )
    service.add_remote(agent_template=first)
    service.add_remote(agent_template=second)

    for filters, expected in (
        ({}, [second, first]),
        ({"agent_type": "mock_beta"}, [first]),
        ({"search": "TEST.A"}, [second]),
        ({"search": "alpha"}, [first]),
        ({"search": "first"}, [second]),
        ({"sort": "-label"}, [first, second]),
        ({"sort": "name"}, [first, second]),
        ({"ids": [first.agent_template_id]}, [first]),
        ({"id_prefix": str(second.agent_template_id)}, [second]),
        ({"limit": 1, "offset": 1}, [first]),
    ):
        assert service.get_all(**filters) == expected, filters


# Remote templates are listed like those of extensions, and need no loading.
async def test_listener_template_list_filters_searches_and_sorts_by_its_fields():
    service = ListenerTemplatesService(
        extension_registry=ExtensionRegistry(),
        listener_template_kind=ListenerTemplateKind(),
    )
    first, second = (
        SimpleNamespace(
            listener_template_id=uuid.uuid4(),
            label=template_label,
            name=name,
            description=description,
            listener_type=listener_type,
        )
        for template_label, name, description, listener_type in (
            ("test.b", "alpha", "second template", "mock_beta"),
            ("test.a", "zulu", "first template", "mock_alpha"),
        )
    )
    service.add_remote(listener_template=first)
    service.add_remote(listener_template=second)

    for filters, expected in (
        ({}, [second, first]),
        ({"listener_type": "mock_beta"}, [first]),
        ({"search": "TEST.A"}, [second]),
        ({"search": "alpha"}, [first]),
        ({"search": "first"}, [second]),
        ({"sort": "-label"}, [first, second]),
        ({"sort": "name"}, [first, second]),
        ({"ids": [first.listener_template_id]}, [first]),
        ({"id_prefix": str(second.listener_template_id)}, [second]),
        ({"limit": 1, "offset": 1}, [first]),
    ):
        assert service.get_all(**filters) == expected, filters
