import asyncio
import uuid
from types import SimpleNamespace

import packaging.requirements as requirements
import packaging.version as pv
import pytest

from consortium.server.exceptions.service_exceptions.extensions_service_exceptions import (
    ConflictingExtensionLabelError,
    DuplicateExtensionLabelError,
    ExtensionAlreadyRegisteredError,
    ExtensionDependencyNotFoundError,
    ExtensionHasDependentsError,
    ExtensionLabelNotFoundError,
    ExtensionNotFoundError,
    ExtensionsServiceShuttingDownError,
    ExtensionUnloadInProgressError,
)
from consortium.server.services.extensions.extension_load_order import (
    validate_extension_dependencies,
)
from consortium.server.services.extensions.extension_registry import (
    ExtensionRegistry,
)
from consortium.server.services.extensions.kinds.extension_kind import (
    ExtensionKind,
)

pytestmark = pytest.mark.anyio

# The registry on stand-in kinds and extensions: it reads nothing from an extension but
# its label, version, dependencies and ID.


class _Kind(ExtensionKind):
    manifest_type = "plugin"
    not_found = ExtensionNotFoundError

    def get_id(self, loaded):
        return loaded.id

    def assemble(self, entry):
        return entry


class _OtherKind(_Kind):
    manifest_type = "agent"


def _extension(label: str, *dependencies: str, version: str = "1.0"):
    return SimpleNamespace(
        id=uuid.uuid4(),
        label=label,
        version=pv.Version(version),
        extension_dependencies={requirements.Requirement(d) for d in dependencies},
    )


@pytest.fixture
def registry():
    return ExtensionRegistry()


@pytest.fixture
def kind():
    return _Kind()


async def _load(registry, kind, extension):
    await registry.reserve(kind, extension, validate_extension_dependencies)
    await registry.commit(extension.label, extension)
    return extension


async def test_a_committed_extension_is_read_by_label_and_kind_in_commit_order(
    registry, kind
):
    other = _OtherKind()
    first = await _load(registry, kind, _extension("first"))
    second = await _load(registry, other, _extension("second", "first"))
    third = await _load(registry, kind, _extension("third"))

    assert registry.get_entry("second") == (other, second)
    assert registry.get_extensions() == [first, second, third]
    assert registry.get_extensions(kind) == [first, third]
    assert registry.get_extensions(other) == [second]
    assert registry.get_entries() == [(kind, first), (other, second), (kind, third)]
    assert registry.get_dependents("first") == [second]
    assert registry.is_registered(first)
    with pytest.raises(ExtensionLabelNotFoundError):
        registry.get_entry("missing")


async def test_an_extension_is_found_by_the_id_of_its_kind_and_by_no_other(
    registry, kind
):
    other = _OtherKind()
    first = await _load(registry, kind, _extension("first"))
    second = await _load(registry, other, _extension("second"))

    for extension_id in (first.id, str(first.id)):
        assert registry.get_extension_by_id(kind, extension_id) is first
    # An ID is looked up among the extensions of that kind only.
    with pytest.raises(ExtensionNotFoundError):
        registry.get_extension_by_id(kind, second.id)
    with pytest.raises(ExtensionNotFoundError):
        registry.get_extension_by_id(kind, uuid.uuid4())


async def test_a_reserved_extension_is_not_visible_until_it_is_committed(
    registry, kind
):
    extension = _extension("pending")
    await registry.reserve(kind, extension, validate_extension_dependencies)

    assert registry.get_extensions() == []
    assert not registry.is_registered(extension)
    await registry.commit("pending", extension)
    assert registry.get_extensions() == [extension]


async def test_a_released_label_can_be_reserved_again(registry, kind):
    await registry.reserve(kind, _extension("pending"), validate_extension_dependencies)
    await registry.release("pending")
    await registry.release("pending")  # Releasing what is not reserved is harmless.

    await _load(registry, kind, _extension("pending"))
    assert [e.label for e in registry.get_extensions()] == ["pending"]


async def test_committing_what_is_not_reserved_is_refused(registry):
    with pytest.raises(RuntimeError):
        await registry.commit("pending", _extension("pending"))


async def test_the_label_of_a_committed_extension_is_a_duplicate_in_any_kind(
    registry, kind
):
    await _load(registry, kind, _extension("taken"))

    with pytest.raises(DuplicateExtensionLabelError):
        await registry.reserve(
            _OtherKind(), _extension("taken"), validate_extension_dependencies
        )


async def test_the_label_of_a_reserved_extension_conflicts(registry, kind):
    await registry.reserve(kind, _extension("taken"), validate_extension_dependencies)

    with pytest.raises(ConflictingExtensionLabelError):
        await registry.reserve(
            _OtherKind(), _extension("taken"), validate_extension_dependencies
        )


async def test_the_same_extension_cannot_be_registered_twice(registry, kind):
    extension = await _load(registry, kind, _extension("once"))
    renamed = SimpleNamespace(**{**vars(extension), "label": "twice"})

    with pytest.raises(ExtensionAlreadyRegisteredError):
        registry.ensure_not_registered(kind, renamed)


async def test_a_refused_reservation_changes_nothing(registry, kind):
    with pytest.raises(ExtensionDependencyNotFoundError):
        await registry.reserve(
            kind, _extension("lonely", "missing"), validate_extension_dependencies
        )

    assert registry.get_extensions() == []
    await _load(registry, kind, _extension("lonely"))


async def test_dependencies_are_checked_against_committed_extensions_of_any_kind(
    registry, kind
):
    base = _extension("base")
    await registry.reserve(kind, base, validate_extension_dependencies)
    # A dependency that is only reserved is not loaded yet.
    with pytest.raises(ExtensionDependencyNotFoundError):
        await registry.reserve(
            _OtherKind(), _extension("top", "base"), validate_extension_dependencies
        )
    await registry.commit("base", base)

    await _load(registry, _OtherKind(), _extension("top", "base"))


async def test_unloading_is_refused_while_a_loaded_extension_depends_on_it(
    registry, kind
):
    await _load(registry, kind, _extension("base"))
    top = await _load(registry, _OtherKind(), _extension("top", "base"))

    with pytest.raises(ExtensionHasDependentsError) as refused:
        await registry.begin_unload("base")
    assert "top" in str(refused.value)

    await registry.begin_unload("top")
    await registry.finish_unload("top")
    assert not registry.is_registered(top)
    await registry.begin_unload("base")


async def test_unloading_is_refused_while_a_reserved_extension_depends_on_it(
    registry, kind
):
    await _load(registry, kind, _extension("base"))
    await registry.reserve(
        _OtherKind(), _extension("top", "base"), validate_extension_dependencies
    )

    with pytest.raises(ExtensionHasDependentsError):
        await registry.begin_unload("base")

    await registry.release("top")
    await registry.begin_unload("base")


async def test_a_second_unload_of_a_label_is_refused_until_the_first_ends(
    registry, kind
):
    extension = await _load(registry, kind, _extension("base"))
    assert await registry.begin_unload("base") == (kind, extension)

    with pytest.raises(ExtensionUnloadInProgressError):
        await registry.begin_unload("base")

    # It stays registered, and its label is not free, while it is being unloaded.
    assert registry.get_entry("base") == (kind, extension)
    assert not registry.is_registered(extension)
    with pytest.raises(ConflictingExtensionLabelError):
        await registry.reserve(
            kind, _extension("base"), validate_extension_dependencies
        )

    await registry.abort_unload("base")
    assert registry.is_registered(extension)
    await registry.begin_unload("base")


async def test_an_aborted_unload_restores_the_extension_where_it_was(registry, kind):
    first = await _load(registry, kind, _extension("first"))
    second = await _load(registry, kind, _extension("second"))
    third = await _load(registry, kind, _extension("third"))

    await registry.begin_unload("second")
    await registry.abort_unload("second")

    assert registry.get_extensions() == [first, second, third]


async def test_an_extension_being_unloaded_is_not_a_dependency_for_new_loads(
    registry, kind
):
    await _load(registry, kind, _extension("base"))
    await registry.begin_unload("base")

    with pytest.raises(ExtensionDependencyNotFoundError):
        await registry.reserve(
            kind, _extension("top", "base"), validate_extension_dependencies
        )

    await registry.abort_unload("base")
    await _load(registry, kind, _extension("top", "base"))


async def test_a_finished_unload_frees_the_label(registry, kind):
    await _load(registry, kind, _extension("base"))
    await registry.begin_unload("base")
    await registry.finish_unload("base")
    await registry.finish_unload("base")  # Finishing twice is harmless.

    assert registry.get_extensions() == []
    await _load(registry, kind, _extension("base"))


async def test_unloading_what_is_not_loaded_is_refused(registry, kind):
    await registry.reserve(kind, _extension("pending"), validate_extension_dependencies)

    with pytest.raises(ExtensionLabelNotFoundError):
        await registry.begin_unload("pending")
    with pytest.raises(ExtensionLabelNotFoundError):
        await registry.begin_unload("missing")


async def test_discard_removes_an_extension_that_has_dependents(registry, kind):
    await _load(registry, kind, _extension("base"))
    await _load(registry, kind, _extension("top", "base"))

    # The dependency goes first, while the dependent still needs it.
    await registry.discard("base")
    assert [extension.label for extension in registry.get_extensions()] == ["top"]
    await registry.discard("top")
    await registry.discard("top")

    assert registry.get_extensions() == []


async def test_a_closed_registry_refuses_to_reserve_and_to_begin_an_unload(
    registry, kind
):
    await _load(registry, kind, _extension("base"))

    await registry.close()
    await registry.close()  # Closing twice is harmless.

    with pytest.raises(ExtensionsServiceShuttingDownError):
        await registry.reserve(kind, _extension("new"), validate_extension_dependencies)
    with pytest.raises(ExtensionsServiceShuttingDownError):
        await registry.begin_unload("base")
    # Refused before anything is looked up.
    with pytest.raises(ExtensionsServiceShuttingDownError):
        await registry.begin_unload("missing")
    assert [extension.label for extension in registry.get_extensions()] == ["base"]


async def test_a_closed_registry_refuses_to_commit_and_keeps_the_reservation(
    registry, kind
):
    pending = _extension("pending")
    await registry.reserve(kind, pending, validate_extension_dependencies)
    await registry.close()

    with pytest.raises(ExtensionsServiceShuttingDownError):
        await registry.commit("pending", pending)

    # Nothing was committed, and the label is still held until its owner releases it.
    assert registry.get_extensions() == []
    assert registry.get_unsettled_labels() == ["pending"]
    await registry.release("pending")
    assert registry.get_unsettled_labels() == []


# The condition `wait_until_settled` waits on. A waiter is blocked once its future is in
# the condition's waiters and not done: only then does a notification have anything to
# deliver, so every settling operation below is made after this.
async def _wait_until_blocked(registry: ExtensionRegistry) -> None:
    async with asyncio.timeout(2):
        while not any(not future.done() for future in registry._settled._waiters):
            await asyncio.sleep(0)


async def _start_waiter(registry: ExtensionRegistry) -> asyncio.Task:
    waiter = asyncio.create_task(registry.wait_until_settled())
    await _wait_until_blocked(registry)
    assert not waiter.done()
    return waiter


async def _assert_settles(waiter: asyncio.Task) -> None:
    async with asyncio.timeout(2):
        await waiter


@pytest.mark.parametrize(
    ("operation", "arguments"),
    [("commit", ("pending", _extension("pending"))), ("release", ("pending",))],
    ids=["commit", "release"],
)
async def test_a_blocked_waiter_is_woken_when_a_reservation_ends(
    registry, kind, operation, arguments
):
    await registry.reserve(kind, _extension("pending"), validate_extension_dependencies)
    waiter = await _start_waiter(registry)

    await getattr(registry, operation)(*arguments)

    await _assert_settles(waiter)


@pytest.mark.parametrize("operation", ["finish_unload", "abort_unload", "discard"])
async def test_a_blocked_waiter_is_woken_when_an_unload_ends(registry, kind, operation):
    await _load(registry, kind, _extension("loaded"))
    await registry.begin_unload("loaded")
    waiter = await _start_waiter(registry)

    await getattr(registry, operation)("loaded")

    await _assert_settles(waiter)


async def test_a_blocked_waiter_stays_blocked_until_everything_has_settled(
    registry, kind
):
    await _load(registry, kind, _extension("loaded"))
    await registry.begin_unload("loaded")
    await registry.reserve(kind, _extension("pending"), validate_extension_dependencies)
    waiter = await _start_waiter(registry)

    await registry.release("pending")
    # Woken, found the unload still in progress, and blocked again.
    await _wait_until_blocked(registry)
    assert not waiter.done()

    await registry.abort_unload("loaded")
    await _assert_settles(waiter)


async def test_a_spurious_wakeup_does_not_release_a_blocked_waiter(registry, kind):
    await registry.reserve(kind, _extension("pending"), validate_extension_dependencies)
    waiter = await _start_waiter(registry)

    async with registry._settled:
        registry._settled.notify_all()
    await _wait_until_blocked(registry)
    assert not waiter.done()

    await registry.release("pending")
    await _assert_settles(waiter)


async def test_waiting_for_a_registry_that_is_settled_returns_at_once(registry, kind):
    await _load(registry, kind, _extension("base"))

    async with asyncio.timeout(2):
        await registry.wait_until_settled()


async def test_of_concurrent_reservations_of_a_label_only_one_succeeds(registry, kind):
    results = await asyncio.gather(
        *(
            registry.reserve(kind, _extension("same"), validate_extension_dependencies)
            for _ in range(5)
        ),
        return_exceptions=True,
    )

    assert sum(result is None for result in results) == 1
    assert all(
        isinstance(result, ConflictingExtensionLabelError)
        for result in results
        if result is not None
    )
    await registry.commit("same", _extension("same"))
    assert len(registry.get_extensions()) == 1


@pytest.mark.parametrize("unload_first", [True, False])
async def test_a_dependent_and_the_unload_of_its_dependency_cannot_both_succeed(
    registry, kind, unload_first
):
    await _load(registry, kind, _extension("base"))
    unload = registry.begin_unload("base")
    reserve = registry.reserve(
        kind, _extension("top", "base"), validate_extension_dependencies
    )

    results = await asyncio.gather(
        *((unload, reserve) if unload_first else (reserve, unload)),
        return_exceptions=True,
    )

    unloaded = not isinstance(results[0 if unload_first else 1], Exception)
    reserved = not isinstance(results[1 if unload_first else 0], Exception)
    # Either the unload won, and the dependent could not depend on it, or the dependent
    # won, and the unload was refused.
    assert unloaded != reserved
