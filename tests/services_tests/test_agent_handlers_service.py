import pathlib
from types import SimpleNamespace

import pytest

from consortium.framework.service_exceptions.agent_handlers_service_exceptions import (
    AgentHandlerNotFoundError,
    ConflictingAgentCapabilityNameError,
    DuplicateAgentTypeNameError,
    InvalidCapabilityReferenceTargetError,
    ReferencedAgentCapabilityNotFoundError,
)
from consortium.framework.service_exceptions.extensions_service_exceptions import (
    ExtensionDependencyNotFoundError,
    ExtensionHasDependentsError,
)
from consortium.server.models.server_models import ExtensionTimeoutsConfigModel
from consortium.server.services.agent_handlers_service import AgentHandlersService
from consortium.server.services.extensions.extension_registry import (
    ExtensionRegistry,
)
from consortium.server.services.extensions.extensions_service import ExtensionsService
from consortium.server.services.extensions.kinds.agent_handler_kind import (
    AgentHandlerKind,
)
from consortium.server.services.extensions.kinds.plugin_kind import PluginKind
from consortium.server.services.release_service import ReleaseService
from tests.extension_services_helpers import make_extension_services
from tests.services_tests.conftest import make_app_service
from tests.services_tests.mocks.fake_extensions import write_fake_extension
from tests.services_tests.mocks.paths_service import make_mock_paths_service

pytestmark = pytest.mark.anyio

_CONSORTIUM_ROOT = pathlib.Path(__file__).parents[2]


@pytest.fixture
def env(extension_directory):
    """The agent handlers service over an extensions service that loads handlers and
    plugins."""
    kind = AgentHandlerKind()
    registry = ExtensionRegistry()
    return SimpleNamespace(
        handlers=AgentHandlersService(
            extension_registry=registry,
            agent_handler_kind=kind,
        ),
        extensions=ExtensionsService(
            kinds=[kind, PluginKind(extension_timeouts=ExtensionTimeoutsConfigModel())],
            registry=registry,
            release_service=ReleaseService(
                release_json_file=_CONSORTIUM_ROOT / "data" / "release.json"
            ),
            paths_service=make_mock_paths_service(
                consortium_root=extension_directory.parent
            ),
            app_service=make_app_service(),
            get_extension_services=lambda extension_label: make_extension_services(),
            extensions_directory=extension_directory,
            extension_timeouts=ExtensionTimeoutsConfigModel(),
        ),
        root=extension_directory,
        kind=kind,
    )


def _write_handler(env, name: str, agent_type: str) -> pathlib.Path:
    return write_fake_extension(
        root=env.root,
        directory_name=name,
        kind="agent-handler",
        label=f"fake.{name}",
        agent_type=agent_type,
    )


async def test_a_handler_is_found_by_the_agent_type_it_owns_while_it_is_loaded(env):
    first = await env.extensions.load_extension_from_directory(
        _write_handler(env, "first", agent_type="type_1")
    )
    second = await env.extensions.load_extension_from_directory(
        _write_handler(env, "second", agent_type="type_2")
    )

    assert env.handlers.get_all_agent_handlers() == [first, second]
    assert env.handlers.get_agent_handler_by_agent_type("type_1") is first
    assert env.handlers.get_agent_handler_by_agent_type("type_2") is second

    await env.extensions.unload_extension(label=first.label)

    assert env.handlers.get_all_agent_handlers() == [second]
    with pytest.raises(AgentHandlerNotFoundError, match="'type_1'"):
        env.handlers.get_agent_handler_by_agent_type("type_1")


async def test_a_handler_cannot_own_the_agent_type_of_a_loaded_handler(env):
    first = await env.extensions.load_extension_from_directory(
        _write_handler(env, "first", agent_type="shared")
    )
    second = _write_handler(env, "second", agent_type="shared")

    with pytest.raises(DuplicateAgentTypeNameError):
        await env.extensions.load_extension_from_directory(second)
    assert env.handlers.get_all_agent_handlers() == [first]

    # The agent type is free again once its owner is gone, so a reload keeps it too.
    reloaded = await env.extensions.reload_extension(label=first.label)
    assert env.handlers.get_agent_handler_by_agent_type("shared") is reloaded
    await env.extensions.unload_extension(label=first.label)
    replacement = await env.extensions.load_extension_from_directory(second)
    assert env.handlers.get_agent_handler_by_agent_type("shared") is replacement


_REUSING_HANDLER = """\
from consortium.framework.agents import (
    BaseAgentCapability,
    BaseAgentHandler,
    CapabilityReference,
)

{capability_classes}

class AgentHandler(BaseAgentHandler):
    label = {label!r}
    agent_type = {agent_type!r}
    extension_dependencies = {dependencies!r}
    capabilities = {{{capabilities}}}
"""


# Writes a handler `fake.<name>` with a capability class of its own for each of `own`,
# and a `CapabilityReference(...)` for each of `references`, given as the source of its
# arguments. It depends on `fake.<dependency>` for each of `depends_on`.
def _write_reusing_handler(
    env,
    name: str,
    own: tuple[str, ...] = (),
    references: tuple[str, ...] = (),
    depends_on: tuple[str, ...] = (),
    agent_type: str | None = None,
    enabled: bool = True,
) -> pathlib.Path:
    directory = write_fake_extension(
        root=env.root,
        directory_name=name,
        kind="agent-handler",
        label=f"fake.{name}",
        enabled=enabled,
    )
    (directory / "agent_handler.py").write_text(
        _REUSING_HANDLER.format(
            capability_classes="\n".join(
                f"class {capability.title()}(BaseAgentCapability):\n"
                f"    name = {capability!r}\n"
                for capability in own
            ),
            label=f"fake.{name}",
            agent_type=agent_type,
            dependencies={f"fake.{dependency}" for dependency in depends_on},
            capabilities=", ".join(
                [
                    *(capability.title() for capability in own),
                    *(f"CapabilityReference({reference})" for reference in references),
                ]
            ),
        ),
        encoding="utf-8",
    )
    return directory


# Loads everything written so far as the server does at startup, and returns the handlers
# that loaded by the name they were written with.
async def _load_handlers(env) -> dict:
    await env.extensions.load_framework_extensions()
    return {
        handler.label.removeprefix("fake."): handler
        for handler in env.handlers.get_all_agent_handlers()
    }


@pytest.mark.parametrize(
    ("arguments", "reused"),
    [
        ("'fake.base'", {"ls", "cat", "rm"}),
        ("'fake.base', include='ls'", {"ls"}),
        ("'fake.base', include={'ls', 'cat'}", {"ls", "cat"}),
        ("'fake.base', exclude='rm'", {"ls", "cat"}),
        ("'fake.base', exclude={'ls', 'rm'}", {"cat"}),
        ("'fake.base', exclude=set()", {"ls", "cat", "rm"}),
    ],
)
async def test_a_handler_reuses_the_capabilities_it_references(env, arguments, reused):
    _write_reusing_handler(env, "base", own=("ls", "cat", "rm"), agent_type="base")
    _write_reusing_handler(
        env,
        "agent",
        own=("ping",),
        references=(arguments,),
        depends_on=("base",),
        agent_type="agent",
    )

    handlers = await _load_handlers(env)

    capabilities = handlers["agent"].capabilities
    assert capabilities.keys() == {"ping"} | reused
    for name in reused:
        assert capabilities[name] is handlers["base"].capabilities[name]
    assert handlers["base"].capabilities.keys() == {"ls", "cat", "rm"}


async def test_a_handler_replaces_a_capability_it_excludes_with_its_own(env):
    _write_reusing_handler(env, "base", own=("ls", "rm"))
    _write_reusing_handler(
        env,
        "agent",
        own=("rm",),
        references=("'fake.base', exclude='rm'",),
        depends_on=("base",),
    )

    handlers = await _load_handlers(env)

    base, agent = handlers["base"].capabilities, handlers["agent"].capabilities
    assert agent["ls"] is base["ls"]
    assert agent["rm"] is not base["rm"]


async def test_a_handler_reuses_capabilities_of_several_handlers(env):
    _write_reusing_handler(env, "files", own=("ls", "cat"))
    _write_reusing_handler(env, "network", own=("scan",))
    _write_reusing_handler(
        env,
        "agent",
        references=("'fake.files'", "'fake.network'"),
        depends_on=("files", "network"),
    )

    handlers = await _load_handlers(env)

    assert handlers["agent"].capabilities.keys() == {"ls", "cat", "scan"}


# The labels are in the reverse of the order the handlers have to load in.
async def test_a_handler_reuses_what_the_handler_it_references_reuses(env):
    _write_reusing_handler(env, "c", own=("ls", "rm"))
    _write_reusing_handler(
        env,
        "b",
        own=("rm",),
        references=("'fake.c', exclude='rm'",),
        depends_on=("c",),
    )
    _write_reusing_handler(env, "a", references=("'fake.b'",), depends_on=("b",))

    handlers = await _load_handlers(env)

    assert handlers["a"].capabilities == handlers["b"].capabilities
    assert handlers["a"].capabilities["ls"] is handlers["c"].capabilities["ls"]
    assert handlers["a"].capabilities["rm"] is not handlers["c"].capabilities["rm"]


async def test_one_capability_reused_through_two_handlers_does_not_conflict(env):
    _write_reusing_handler(env, "base", own=("ls",))
    for name in ("left", "right"):
        _write_reusing_handler(
            env, name, references=("'fake.base'",), depends_on=("base",)
        )
    _write_reusing_handler(
        env,
        "agent",
        references=("'fake.left'", "'fake.right'"),
        depends_on=("left", "right"),
    )

    handlers = await _load_handlers(env)

    assert handlers["agent"].capabilities == handlers["base"].capabilities


async def test_handlers_without_an_agent_type_load_together_and_own_none(env):
    for name in ("first", "second"):
        _write_reusing_handler(env, name, own=("ls",), agent_type=None)

    handlers = await _load_handlers(env)

    assert handlers.keys() == {"first", "second"}
    with pytest.raises(AgentHandlerNotFoundError):
        env.handlers.get_agent_handler_by_agent_type("fake.first")


@pytest.mark.parametrize("disabled", [False, True], ids=["missing", "disabled"])
async def test_a_handler_does_not_load_without_the_handler_it_references(env, disabled):
    if disabled:
        _write_reusing_handler(env, "base", own=("ls",), enabled=False)
    agent = _write_reusing_handler(
        env, "agent", references=("'fake.base'",), depends_on=("base",)
    )
    _write_reusing_handler(env, "unrelated", own=("ls",))

    assert (await _load_handlers(env)).keys() == {"unrelated"}
    with pytest.raises(ExtensionDependencyNotFoundError):
        await env.extensions.load_extension_from_directory(agent)


async def test_a_handler_cannot_reference_an_extension_that_is_not_a_handler(env):
    plugin = write_fake_extension(
        root=env.root, directory_name="plugin", kind="plugin", label="fake.plugin"
    )
    agent = _write_reusing_handler(
        env, "agent", references=("'fake.plugin'",), depends_on=("plugin",)
    )
    await env.extensions.load_extension_from_directory(plugin)

    with pytest.raises(InvalidCapabilityReferenceTargetError):
        await env.extensions.load_extension_from_directory(agent)
    assert env.handlers.get_all_agent_handlers() == []


@pytest.mark.parametrize("parameter", ["include", "exclude"])
async def test_a_handler_cannot_name_a_capability_the_referenced_handler_lacks(
    env, parameter
):
    base = _write_reusing_handler(env, "base", own=("ls",))
    agent = _write_reusing_handler(
        env,
        "agent",
        references=(f"'fake.base', {parameter}={{'ls', 'absent'}}",),
        depends_on=("base",),
    )
    loaded_base = await env.extensions.load_extension_from_directory(base)

    with pytest.raises(ReferencedAgentCapabilityNotFoundError, match="absent"):
        await env.extensions.load_extension_from_directory(agent)
    assert env.handlers.get_all_agent_handlers() == [loaded_base]


@pytest.mark.parametrize(
    ("own", "references"),
    [
        (("ls",), ("'fake.first'",)),
        ((), ("'fake.first'", "'fake.second'")),
    ],
    ids=["own-and-referenced", "two-referenced"],
)
async def test_a_handler_cannot_have_two_capabilities_of_one_name(env, own, references):
    first = _write_reusing_handler(env, "first", own=("ls",))
    second = _write_reusing_handler(env, "second", own=("ls",))
    agent = _write_reusing_handler(
        env,
        "agent",
        own=own,
        references=references,
        depends_on=("first", "second"),
    )
    loaded = [
        await env.extensions.load_extension_from_directory(directory)
        for directory in (first, second)
    ]

    with pytest.raises(ConflictingAgentCapabilityNameError, match="'ls'"):
        await env.extensions.load_extension_from_directory(agent)
    assert env.handlers.get_all_agent_handlers() == loaded


async def test_a_referenced_handler_stays_loaded_while_it_is_reused(env):
    _write_reusing_handler(env, "base", own=("ls",))
    _write_reusing_handler(
        env, "agent", references=("'fake.base'",), depends_on=("base",)
    )
    handlers = await _load_handlers(env)

    with pytest.raises(ExtensionHasDependentsError):
        await env.extensions.unload_extension(label="fake.base")
    assert env.handlers.get_all_agent_handlers() == [
        handlers["base"],
        handlers["agent"],
    ]

    await env.extensions.unload_extension(label="fake.agent")
    await env.extensions.unload_extension(label="fake.base")
    assert env.handlers.get_all_agent_handlers() == []


# The base is loaded afresh in between, so the same handler gets its new classes.
async def test_an_unloaded_handler_that_is_loaded_again_resolves_its_references(env):
    _write_reusing_handler(env, "base", own=("ls",))
    _write_reusing_handler(
        env, "agent", own=("ping",), references=("'fake.base'",), depends_on=("base",)
    )
    await _load_handlers(env)

    agent = await env.extensions.unload_extension(label="fake.agent")
    base = await env.extensions.reload_extension(label="fake.base")
    await env.extensions.load_extension(loaded=agent, kind=env.kind)

    assert agent.capabilities.keys() == {"ping", "ls"}
    assert agent.capabilities["ls"] is base.capabilities["ls"]
