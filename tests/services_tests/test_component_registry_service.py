import pathlib
import uuid
from unittest.mock import MagicMock

import pytest

from consortium.server.exceptions.service_exceptions.components_service_exceptions import (
    ComponentAlreadyRegisteredError,
    ComponentNotFoundError,
    DuplicateComponentLabelError,
)
from consortium.server.services.component_loader_services.component_loader_service import (
    ComponentLoadingExceptions,
)
from consortium.server.services.component_registry_services.component_registry_service import (
    ComponentRegistryService,
)

pytestmark = pytest.mark.anyio

# The registry behaviour every component kind shares, on the base registry with its
# default load and unload procedures. The loader is a stand-in: these tests decide what
# it finds in a directory.

_DIRECTORY = pathlib.Path("/components/component")


class _Component:
    def __init__(self, label: str = "component.label"):
        self.component_id = uuid.uuid4()
        self.label = label
        self.root_directory = _DIRECTORY
        self.component_dependencies = set()


class _Registry(ComponentRegistryService):
    def _get_component_id(self, component):
        return component.component_id


@pytest.fixture
def loader():
    loader = MagicMock()
    loader.validate_component_component_dependencies.return_value = True
    loader._component_exceptions = ComponentLoadingExceptions()
    return loader


@pytest.fixture
def registry(loader):
    return _Registry(
        component_loader_service=loader,
        component_framework_directory=pathlib.Path("/components"),
    )


def test_registered_components_can_be_found(registry):
    first, second = _Component("first"), _Component("second")
    registry.register_component(first)
    registry.register_component(second)

    assert registry.get_all_components() == [first, second]
    for component_id in (first.component_id, str(first.component_id)):
        assert (
            registry.get_component_by_component_id(component_id=component_id) is first
        )
    assert registry.get_components_by_label("second") == [second]
    assert registry.get_components_by_label("missing") == []
    with pytest.raises(ComponentNotFoundError):
        registry.get_component_by_component_id(component_id=uuid.uuid4())


@pytest.mark.parametrize("register", ["register", "load"])
async def test_a_component_id_or_label_can_only_be_registered_once(registry, register):
    async def _add(component):
        if register == "register":
            registry.register_component(component)
        else:
            await registry.load_component(component=component)

    existing = _Component("shared")
    await _add(existing)

    with pytest.raises(ComponentAlreadyRegisteredError):
        await _add(existing)
    with pytest.raises(DuplicateComponentLabelError):
        await _add(_Component("shared"))
    assert registry.get_all_components() == [existing]


def test_components_without_a_label_never_conflict(registry):
    registry.register_component(_Component(""))
    registry.register_component(_Component(""))

    assert len(registry.get_all_components()) == 2


@pytest.mark.parametrize("method", ["register", "load"])
async def test_components_come_from_what_the_loader_finds_in_a_directory(
    registry, loader, method
):
    async def _from_directory():
        if method == "register":
            return registry.register_component_from_directory(directory=_DIRECTORY)
        return await registry.load_component_from_directory(directory=_DIRECTORY)

    loader.get_component_from_directory.return_value = None
    assert await _from_directory() is None

    component = _Component()
    loader.get_component_from_directory.return_value = component
    assert await _from_directory() is component
    assert registry.get_all_components() == [component]


async def test_unload_and_reload(registry, loader):
    old = _Component()
    await registry.load_component(component=old)
    new = _Component()
    loader.get_component_from_directory.return_value = new

    reloaded = await registry.reload_component_by_component_id(
        component_id=old.component_id
    )

    assert reloaded is new
    assert registry.get_all_components() == [new]
    # The new component is loaded from the directory the old one came from.
    assert loader.get_component_from_directory.call_args.kwargs["directory"] == (
        _DIRECTORY
    )

    unloaded = await registry.unload_component_by_component_id(
        component_id=new.component_id
    )
    assert unloaded is new
    assert registry.get_all_components() == []
    with pytest.raises(ComponentNotFoundError):
        await registry.unload_component_by_component_id(component_id=new.component_id)
