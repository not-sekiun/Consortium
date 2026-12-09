import importlib
import inspect
import pathlib

from pydantic import BaseModel

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
API_MODELS_DIR = REPO_ROOT / "consortium" / "api" / "models"


def _wire_models() -> list[type[BaseModel]]:
    models: list[type[BaseModel]] = []
    for py_file in sorted(API_MODELS_DIR.rglob("*.py")):
        if py_file.name == "__init__.py":
            continue
        module_name = ".".join(py_file.relative_to(REPO_ROOT).with_suffix("").parts)
        module = importlib.import_module(module_name)
        for _, member in inspect.getmembers(module, inspect.isclass):
            if issubclass(member, BaseModel) and member.__module__ == module_name:
                models.append(member)
    return models


def test_wire_models_have_no_default_factories():
    """A wire model validates what the other side sent; it must never mint values.

    A default_factory (uuid4, utc_now, ...) on a wire model silently fabricates a field
    the sender failed to send, and makes the field optional in the published schema.
    Minting IDs and timestamps is the job of the internal object that owns them.
    """
    violations = [
        f"{model.__module__}.{model.__qualname__}.{name}"
        for model in _wire_models()
        for name, field in model.model_fields.items()
        if field.default_factory is not None
    ]

    assert not violations, (
        "default_factory on wire models in consortium.api.models:\n"
        + "\n".join(violations)
    )
