from types import SimpleNamespace

from consortium.framework._core.extensions import (
    ExtensionServicesMixin,
    construct_bound,
)


class _Extension(ExtensionServicesMixin):
    def __init__(self, name: str) -> None:
        # Reads the bindings from inside `__init__`, as an author's constructor may.
        self.seen_services = self.services
        self.seen_template = self.creating_template
        self.name = name


def test_bindings_are_visible_inside_init():
    services = SimpleNamespace()
    template = object()

    extension = construct_bound(
        cls=_Extension,
        bindings={"_services": services, "creating_template": template},
        arguments={"name": "bound"},
    )

    assert extension.seen_services is services
    assert extension.seen_template is template
    assert extension.name == "bound"


def test_the_class_is_never_mutated():
    first = construct_bound(
        cls=_Extension,
        bindings={"_services": SimpleNamespace(), "creating_template": "a"},
        arguments={"name": "first"},
    )
    second = construct_bound(
        cls=_Extension,
        bindings={"_services": SimpleNamespace(), "creating_template": "b"},
        arguments={"name": "second"},
    )

    assert _Extension._services is None
    assert not hasattr(_Extension, "creating_template")
    assert (first.creating_template, second.creating_template) == ("a", "b")
    assert first.services is not second.services
