import pytest
from argon2 import PasswordHasher

from consortium.server import passwords
from consortium.server.services.extensions.extensions_service import ExtensionsService

_PERSISTENCE_PLUGIN_LABEL = "consortium.plugins.persistence_plugin"


@pytest.fixture(autouse=True)
def fast_password_hasher(monkeypatch):
    """Use cheap Argon2 parameters so tests that create accounts stay fast."""
    monkeypatch.setattr(
        passwords,
        "_hasher",
        PasswordHasher(time_cost=1, memory_cost=8, parallelism=1),
    )
    monkeypatch.setattr(passwords, "_dummy_hash", None)


@pytest.fixture(scope="session", autouse=True)
def isolate_persistence_plugin(tmp_path_factory: pytest.TempPathFactory):
    """Redirect the persistence plugin's file into a per-load temp directory.

    Real server startups load the built-in persistence plugin, whose default
    `persistence.json` lives in the checkout. Redirecting it keeps parallel
    workers and repeated test runs from racing on or polluting that file.
    """
    original_load = ExtensionsService.load_framework_extensions

    async def _load_with_isolated_persistence(self, *args, **kwargs):
        result = await original_load(self, *args, **kwargs)
        for extension in self._registry.get_extensions():
            if getattr(extension, "label", None) == _PERSISTENCE_PLUGIN_LABEL:
                extension.root_directory = tmp_path_factory.mktemp("persistence_plugin")
        return result

    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(
        ExtensionsService,
        "load_framework_extensions",
        _load_with_isolated_persistence,
    )
    try:
        yield
    finally:
        monkeypatch.undo()
