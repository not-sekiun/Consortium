import pathlib
import uuid
from unittest.mock import MagicMock

import pytest

from consortium.server.exceptions.service_exceptions.extensions_service_exceptions import (
    DuplicateExtensionLabelError,
    ExtensionAlreadyRegisteredError,
    ExtensionNotFoundError,
)
from consortium.server.services.extension_kinds.extension_kind import (
    ExtensionKind,
    ExtensionLoadingExceptions,
)
from consortium.server.services.extension_registry_services.extension_registry_service import (
    ExtensionRegistryService,
)

pytestmark = pytest.mark.anyio

# The registry behaviour every extension kind shares, on the registry with a kind
# that has the default register and unregister steps. The loader is a stand-in: these tests decide what
# it finds in a directory.

_DIRECTORY = pathlib.Path("/extensions/extension")


class _Extension:
    def __init__(self, label: str = "extension.label"):
        self.extension_id = uuid.uuid4()
        self.label = label
        self.root_directory = _DIRECTORY
        self.extension_dependencies = set()


# A kind with the default register and unregister steps: only how to read an ID.
class _Kind(ExtensionKind):
    exceptions = ExtensionLoadingExceptions()

    def get_id(self, loaded):
        return loaded.extension_id

    def assemble(self, entry):
        return entry


@pytest.fixture
def loader():
    loader = MagicMock()
    loader.validate_extension_extension_dependencies.return_value = True
    loader.kind = _Kind()
    return loader


@pytest.fixture
def registry(loader):
    return ExtensionRegistryService(
        extension_loader_service=loader,
        extension_framework_directory=pathlib.Path("/extensions"),
    )


def test_registered_extensions_can_be_found(registry):
    first, second = _Extension("first"), _Extension("second")
    registry.register_extension(first)
    registry.register_extension(second)

    assert registry.get_all_extensions() == [first, second]
    for extension_id in (first.extension_id, str(first.extension_id)):
        assert (
            registry.get_extension_by_extension_id(extension_id=extension_id) is first
        )
    assert registry.get_extensions_by_label("second") == [second]
    assert registry.get_extensions_by_label("missing") == []
    with pytest.raises(ExtensionNotFoundError):
        registry.get_extension_by_extension_id(extension_id=uuid.uuid4())


@pytest.mark.parametrize("register", ["register", "load"])
async def test_a_extension_id_or_label_can_only_be_registered_once(registry, register):
    async def _add(extension):
        if register == "register":
            registry.register_extension(extension)
        else:
            await registry.load_extension(extension=extension)

    existing = _Extension("shared")
    await _add(existing)

    with pytest.raises(ExtensionAlreadyRegisteredError):
        await _add(existing)
    with pytest.raises(DuplicateExtensionLabelError):
        await _add(_Extension("shared"))
    assert registry.get_all_extensions() == [existing]


def test_extensions_without_a_label_never_conflict(registry):
    registry.register_extension(_Extension(""))
    registry.register_extension(_Extension(""))

    assert len(registry.get_all_extensions()) == 2


@pytest.mark.parametrize("method", ["register", "load"])
async def test_extensions_come_from_what_the_loader_finds_in_a_directory(
    registry, loader, method
):
    async def _from_directory():
        if method == "register":
            return registry.register_extension_from_directory(directory=_DIRECTORY)
        return await registry.load_extension_from_directory(directory=_DIRECTORY)

    loader.get_extension_from_directory.return_value = None
    assert await _from_directory() is None

    extension = _Extension()
    loader.get_extension_from_directory.return_value = extension
    assert await _from_directory() is extension
    assert registry.get_all_extensions() == [extension]


async def test_unload_and_reload(registry, loader):
    old = _Extension()
    await registry.load_extension(extension=old)
    new = _Extension()
    loader.get_extension_from_directory.return_value = new

    reloaded = await registry.reload_extension_by_extension_id(
        extension_id=old.extension_id
    )

    assert reloaded is new
    assert registry.get_all_extensions() == [new]
    # The new extension is loaded from the directory the old one came from.
    assert loader.get_extension_from_directory.call_args.kwargs["directory"] == (
        _DIRECTORY
    )

    unloaded = await registry.unload_extension_by_extension_id(
        extension_id=new.extension_id
    )
    assert unloaded is new
    assert registry.get_all_extensions() == []
    with pytest.raises(ExtensionNotFoundError):
        await registry.unload_extension_by_extension_id(extension_id=new.extension_id)
