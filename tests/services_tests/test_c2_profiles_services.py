import pathlib
import shutil
from types import SimpleNamespace

import pytest

from consortium.framework.framework_exceptions.extensions_framework_exceptions import (
    InvalidExtensionConfigurationParameterTypeError,
)
from consortium.framework.listeners import (
    BaseListener,
    BaseListenerTemplate,
    BaseListenerType,
)
from consortium.server.exceptions.service_exceptions.agent_profiles_service_exceptions import (
    AgentProfileNotFoundError,
)
from consortium.server.exceptions.service_exceptions.c2_types_service_exceptions import (
    DuplicateAgentTypeNameError,
    ListenerTypeNotFoundError,
    UnresolvableAgentTypeReferenceError,
)
from consortium.server.exceptions.service_exceptions.extensions_service_exceptions import (
    ExtensionDependencyNotFoundError,
    ExtensionHasDependentsError,
)
from consortium.server.exceptions.service_exceptions.listener_profiles_service_exceptions import (
    ListenerProfileNotFoundError,
)
from consortium.server.objects.c2_profile_objects import ListenerProfile
from consortium.server.services.agent_profiles_service import AgentProfilesService
from consortium.server.services.c2_types_service import C2TypesService
from consortium.server.services.extensions.extension_registry import (
    ExtensionRegistry,
)
from consortium.server.services.extensions.extensions_service import ExtensionsService
from consortium.server.services.extensions.kinds.agent_profile_kind import (
    AgentProfileKind,
)
from consortium.server.services.extensions.kinds.listener_profile_kind import (
    ListenerProfileKind,
)
from consortium.server.services.listener_profiles_service import ListenerProfilesService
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
_LISTENER_TYPE = "mock_consortium_1"

# The agent and listener profile services wired as the server wires them: views over one
# registry, loaded by one extensions service, and one C2TypesService, which is also what
# loaded templates reach through `services`. The profiles are copies of the API suite's mocks written into a
# temporary root, so each test imports fresh classes, and the agent's template is edited
# to declare the listener's type compatible.


@pytest.fixture
def c2(extension_directory):
    agent_directory = extension_directory / "agent"
    listener_directory = extension_directory / "listener"
    shutil.copytree(_API_MOCKS / "mock_agent_1", agent_directory)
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
    agent_kind = AgentProfileKind()
    listener_kind = ListenerProfileKind()
    registry = ExtensionRegistry()
    extensions_service = ExtensionsService(
        kinds=[listener_kind, agent_kind],
        registry=registry,
        release_service=ReleaseService(
            release_json_file=_CONSORTIUM_ROOT / "data" / "release.json"
        ),
        paths_service=paths_service,
        app_service=make_app_service(),
        get_extension_services=lambda extension_label: extension_services,
        extensions_directory=extension_directory,
    )
    c2_types = C2TypesService(
        extension_registry=registry,
        listener_profile_kind=listener_kind,
        agent_profile_kind=agent_kind,
    )
    extension_services = make_extension_services(
        c2_types_service=c2_types,
        # A listener lists its connected agents when serialized; there are none here.
        agents_service=SimpleNamespace(get_all_agents=lambda: []),
    )
    return SimpleNamespace(
        types=c2_types,
        agents=AgentProfilesService(
            extension_registry=registry,
            agent_profile_kind=agent_kind,
        ),
        listeners=ListenerProfilesService(
            extension_registry=registry,
            listener_profile_kind=listener_kind,
        ),
        extensions=extensions_service,
        agent_kind=agent_kind,
        listener_kind=listener_kind,
        root=extension_directory,
        agent_directory=agent_directory,
        listener_directory=listener_directory,
    )


async def _load_agent(c2):
    return await c2.extensions.load_extension_from_directory(
        directory=c2.agent_directory, kind=c2.agent_kind
    )


async def _load_listener(c2):
    return await c2.extensions.load_extension_from_directory(
        directory=c2.listener_directory, kind=c2.listener_kind
    )


def _compatible_agent_types(c2) -> list[str]:
    return c2.types.get_compatible_agent_type_names(listener_type_name=_LISTENER_TYPE)


@pytest.mark.parametrize("listener_first", [True, False], ids=["listener", "agent"])
async def test_compatibility_holds_whichever_profile_loads_first(c2, listener_first):
    loads = [_load_listener, _load_agent]
    for load in loads if listener_first else reversed(loads):
        await load(c2)

    assert _compatible_agent_types(c2) == [_AGENT_TYPE]
    assert c2.types.get_compatible_listener_types_from_agent_type_name(
        agent_type_name=_AGENT_TYPE
    ) == [_LISTENER_TYPE]
    assert c2.types.are_c2_types_compatible(
        agent_type_name=_AGENT_TYPE, listener_type_name=_LISTENER_TYPE
    )


@pytest.mark.parametrize("kind", ["agent", "listener"])
async def test_a_reloaded_profile_keeps_its_compatibility(c2, kind):
    agent = await _load_agent(c2)
    listener = await _load_listener(c2)

    if kind == "agent":
        reloaded = await c2.extensions.reload_extension(label=agent.label)
        assert c2.agents.get_all_agent_profiles() == [reloaded]
    else:
        reloaded = await c2.extensions.reload_extension(label=listener.label)
        assert c2.listeners.get_all_listener_profiles() == [reloaded]

    assert _compatible_agent_types(c2) == [_AGENT_TYPE]
    (listener_profile,) = c2.listeners.get_all_listener_profiles()
    assert listener_profile.listener_template.to_json()["listener_type"] == {
        "name": _LISTENER_TYPE,
        "registered_compatible_agent_types": [_AGENT_TYPE],
    }


async def test_compatible_agent_types_on_the_wire_follow_agent_profile_loads(c2):
    listener_profile = await _load_listener(c2)
    template = listener_profile.listener_template
    listener = template.create_listener(
        parameters={
            name: option.default_value for name, option in template.options.items()
        }
    )

    def wire_listener_types() -> list:
        return [
            listener_profile.listener_type.to_json(),
            template.to_json()["listener_type"],
            listener.to_json()["listener_type"],
            listener.to_json_reference()["listener_type"],
        ]

    def expected(compatible: list[str]) -> list:
        return 4 * [
            {"name": _LISTENER_TYPE, "registered_compatible_agent_types": compatible}
        ]

    assert listener_profile.listener_type.registered_compatible_agent_types == []
    assert wire_listener_types() == expected([])

    agent = await _load_agent(c2)
    assert listener_profile.listener_type.registered_compatible_agent_types == [
        _AGENT_TYPE
    ]
    assert wire_listener_types() == expected([_AGENT_TYPE])

    await c2.extensions.unload_extension(label=agent.label)
    assert listener_profile.listener_type.registered_compatible_agent_types == []
    assert wire_listener_types() == expected([])


async def test_pre_instantiated_listener_profile_binds_services_to_its_listener_type(
    c2,
):
    class _DirectListener(BaseListener):
        pass

    class _DirectListenerType(BaseListenerType):
        name = _LISTENER_TYPE

    class _DirectListenerTemplate(BaseListenerTemplate):
        label = "consortium.listeners.direct"
        name = "Direct Listener"
        listener = _DirectListener
        listener_type = _DirectListenerType
        options = set()

        def resolve_listener_endpoint(self, parameters) -> str:
            return ""

    template = _DirectListenerTemplate()
    listener_type = _DirectListenerType()
    template.listener_type = listener_type
    profile = ListenerProfile(
        listener=_DirectListener,
        listener_template=template,
        listener_type=listener_type,
    )

    await c2.extensions.load_extension(loaded=profile, kind=c2.listener_kind)
    assert listener_type.registered_compatible_agent_types == []

    await _load_agent(c2)
    assert listener_type.registered_compatible_agent_types == [_AGENT_TYPE]
    assert listener_type.to_json() == {
        "name": _LISTENER_TYPE,
        "registered_compatible_agent_types": [_AGENT_TYPE],
    }


async def test_unloaded_profiles_and_their_types_are_gone(c2):
    agent = await _load_agent(c2)
    listener = await _load_listener(c2)
    assert (
        c2.agents.get_agent_profile_by_agent_profile_id(
            agent_profile_id=agent.agent_profile_id
        )
        is agent
    )

    await c2.extensions.unload_extension(label=agent.label)
    await c2.extensions.unload_extension(label=listener.label)

    assert c2.agents.get_all_agent_profiles() == []
    assert c2.listeners.get_all_listener_profiles() == []
    assert c2.types.get_all_agent_types() == []
    with pytest.raises(AgentProfileNotFoundError):
        c2.agents.get_agent_profile_by_agent_profile_id(
            agent_profile_id=agent.agent_profile_id
        )
    with pytest.raises(ListenerProfileNotFoundError):
        c2.listeners.get_listener_profile_by_listener_profile_id(
            listener_profile_id=listener.listener_profile_id
        )
    with pytest.raises(ListenerTypeNotFoundError):
        c2.types.get_listener_type_by_name(listener_type_name=_LISTENER_TYPE)


# A second agent profile, copied from the API suite's other mock agent, whose template's
# agent type is replaced: by a string naming another profile's agent type, by a class of
# its own with the given name ("class:<name>"), or by a literal value ("raw:<value>").
# `depends_on` adds that label to the template's `extension_dependencies`, and `label`
# replaces the profile's label.
def _write_second_agent(
    c2,
    agent_type: str,
    depends_on: str | None = None,
    directory_name: str = "second_agent",
    label: str = _SECOND_AGENT_LABEL,
) -> pathlib.Path:
    directory = c2.root / directory_name
    shutil.copytree(_API_MOCKS / "mock_agent_2", directory)
    template = directory / "agent_template.py"
    source = template.read_text(encoding="utf-8")
    assert source.count("agent_type = AgentType") == 1
    assert source.count(f'label = "{_SECOND_AGENT_LABEL}"') == 1
    source = source.replace(f'label = "{_SECOND_AGENT_LABEL}"', f'label = "{label}"')
    if agent_type.startswith("class:"):
        type_module = directory / "agent_type.py"
        type_source = type_module.read_text(encoding="utf-8")
        assert 'name = "mock_beta"' in type_source
        type_module.write_text(
            type_source.replace('name = "mock_beta"', f"name = {agent_type[6:]!r}"),
            encoding="utf-8",
        )
    else:
        source = source.replace(
            "agent_type = AgentType",
            "agent_type = "
            + (agent_type[4:] if agent_type.startswith("raw:") else repr(agent_type)),
        )
    if depends_on is not None:
        source = source.replace(
            "    agent_type = ",
            f"    extension_dependencies = {{{depends_on!r}}}\n    agent_type = ",
        )
    template.write_text(source, encoding="utf-8")
    return directory


async def _load_second_agent(c2, agent_type: str, depends_on: str | None = None):
    return await c2.extensions.load_extension_from_directory(
        directory=_write_second_agent(c2, agent_type, depends_on=depends_on),
        kind=c2.agent_kind,
    )


def _loaded_labels(c2) -> list[str]:
    return sorted(profile.label for profile in c2.agents.get_all_agent_profiles())


async def test_an_agent_type_named_by_reference_resolves_to_the_shared_instance(c2):
    agent = await _load_agent(c2)
    referencing = await _load_second_agent(c2, _AGENT_TYPE, depends_on=_AGENT_LABEL)
    await _load_listener(c2)

    assert referencing.agent_type is agent.agent_type
    assert referencing.agent_template.agent_type is agent.agent_type
    assert c2.types.get_all_agent_types() == [agent.agent_type]


async def test_an_agent_type_is_never_left_stale_by_a_reload_of_the_profile_it_came_from(
    c2,
):
    # A profile that names another's agent type shares that profile's instance of it.
    # Replacing the defining profile would leave the referencing one holding an agent
    # type nothing else lists, so it is refused while the reference stands.
    agent = await _load_agent(c2)
    directory = _write_second_agent(c2, _AGENT_TYPE, depends_on=_AGENT_LABEL)
    referencing = await c2.extensions.load_extension_from_directory(
        directory=directory, kind=c2.agent_kind
    )

    for change in (c2.extensions.reload_extension, c2.extensions.unload_extension):
        with pytest.raises(ExtensionHasDependentsError):
            await change(label=agent.label)
        assert c2.agents.get_all_agent_profiles() == [agent, referencing]
        assert c2.types.get_all_agent_types() == [agent.agent_type]
        assert referencing.agent_type is agent.agent_type

    # Once nothing refers to it, it reloads, and the types follow the new profile.
    await c2.extensions.unload_extension(label=referencing.label)
    reloaded = await c2.extensions.reload_extension(label=agent.label)
    assert c2.types.get_all_agent_types() == [reloaded.agent_type]
    assert reloaded.agent_type is not agent.agent_type
    referencing = await c2.extensions.load_extension_from_directory(
        directory=directory, kind=c2.agent_kind
    )
    assert referencing.agent_type is reloaded.agent_type
    assert c2.types.get_all_agent_types() == [reloaded.agent_type]


@pytest.mark.parametrize(
    ("second_agent_type", "depends_on", "error"),
    [
        ("missing_type", _AGENT_LABEL, UnresolvableAgentTypeReferenceError),
        (_AGENT_TYPE, None, UnresolvableAgentTypeReferenceError),
        (f"class:{_AGENT_TYPE}", None, DuplicateAgentTypeNameError),
        ("raw:42", None, InvalidExtensionConfigurationParameterTypeError),
    ],
    ids=[
        "unresolvable reference",
        "reference to a profile it does not depend on",
        "duplicate name",
        "neither class nor name",
    ],
)
async def test_agent_types_that_cannot_be_told_apart_are_refused_and_not_registered(
    c2, second_agent_type, depends_on, error
):
    agent = await _load_agent(c2)

    with pytest.raises(error):
        await _load_second_agent(c2, second_agent_type, depends_on=depends_on)

    assert c2.agents.get_all_agent_profiles() == [agent]
    assert c2.types.get_all_agent_types() == [agent.agent_type]


async def test_a_reference_loaded_before_the_profile_it_names_is_refused_until_it_loads(
    c2,
):
    directory = _write_second_agent(c2, _AGENT_TYPE, depends_on=_AGENT_LABEL)

    with pytest.raises(ExtensionDependencyNotFoundError):
        await c2.extensions.load_extension_from_directory(
            directory=directory, kind=c2.agent_kind
        )
    assert c2.agents.get_all_agent_profiles() == []

    agent = await _load_agent(c2)
    referencing = await c2.extensions.load_extension_from_directory(
        directory=directory, kind=c2.agent_kind
    )

    assert referencing.agent_type is agent.agent_type


async def test_the_framework_load_puts_a_reference_after_the_profile_it_names(c2):
    # Discovery is sorted by path, so this directory is found before the profile it
    # names ("agent"), and only the dependency order loads it second.
    _write_second_agent(
        c2,
        _AGENT_TYPE,
        depends_on=_AGENT_LABEL,
        directory_name="a_referencing_agent",
    )

    await c2.extensions.load_framework_extensions()

    assert _loaded_labels(c2) == [_AGENT_LABEL, _SECOND_AGENT_LABEL]
    assert len(c2.types.get_all_agent_types()) == 1


@pytest.mark.parametrize(
    ("second_agent_type", "depends_on"),
    [("missing_type", None), ("class:other_type", "consortium.agents.missing")],
    ids=["refused agent type", "missing dependency"],
)
async def test_a_refused_profile_does_not_stop_the_framework_load(
    c2, second_agent_type, depends_on
):
    # Found before "agent", so "agent" only loads if the framework load carries on.
    _write_second_agent(
        c2, second_agent_type, depends_on=depends_on, directory_name="a_bad_agent"
    )

    await c2.extensions.load_framework_extensions()

    assert _loaded_labels(c2) == [_AGENT_LABEL]


async def test_the_framework_load_resolves_a_reference_to_an_already_loaded_profile(
    c2,
):
    agent = await _load_agent(c2)
    # Removed after loading, so the framework load finds only the reference and its
    # dependency is met by the loaded profile alone.
    shutil.rmtree(c2.agent_directory)
    _write_second_agent(c2, _AGENT_TYPE, depends_on=_AGENT_LABEL)

    await c2.extensions.load_framework_extensions()

    assert _loaded_labels(c2) == [_AGENT_LABEL, _SECOND_AGENT_LABEL]
    assert c2.types.get_all_agent_types() == [agent.agent_type]


async def test_a_dependency_cycle_skips_only_the_profiles_in_it(c2):
    third_label = "consortium.agents.mock_3"
    _write_second_agent(c2, "class:second_type", depends_on=third_label)
    _write_second_agent(
        c2,
        "class:third_type",
        depends_on=_SECOND_AGENT_LABEL,
        directory_name="third_agent",
        label=third_label,
    )

    await c2.extensions.load_framework_extensions()

    assert _loaded_labels(c2) == [_AGENT_LABEL]


async def test_a_profile_that_depends_on_itself_does_not_stop_the_framework_load(c2):
    _write_second_agent(c2, "class:other_type", depends_on=_SECOND_AGENT_LABEL)

    await c2.extensions.load_framework_extensions()

    assert _loaded_labels(c2) == [_AGENT_LABEL]


async def test_profiles_sharing_a_label_are_all_skipped_by_the_framework_load(c2):
    _write_second_agent(c2, "class:first_type", directory_name="first_copy")
    _write_second_agent(c2, "class:second_type", directory_name="second_copy")

    await c2.extensions.load_framework_extensions()

    assert _loaded_labels(c2) == [_AGENT_LABEL]
