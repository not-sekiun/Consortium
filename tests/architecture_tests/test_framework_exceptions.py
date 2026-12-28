import importlib
import inspect
import pkgutil

import pytest


@pytest.mark.parametrize(
    "package_name",
    [
        "framework_exceptions",
        "object_exceptions",
        "service_exceptions",
        "signal_exceptions",
    ],
)
def test_every_exception_can_be_imported_from_its_package(package_name):
    package = importlib.import_module(f"consortium.framework.{package_name}")
    defined = {
        name
        for info in pkgutil.iter_modules(package.__path__, f"{package.__name__}.")
        if not info.name.rpartition(".")[2].startswith("_")
        for name, member in vars(importlib.import_module(info.name)).items()
        if inspect.isclass(member) and member.__module__ == info.name
    }

    assert defined
    assert set(getattr(package, "__all__", ())) == defined
