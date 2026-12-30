import uuid
from types import SimpleNamespace

import pytest

from consortium.framework.service_exceptions.collection_service_exceptions import (
    InvalidPageError,
)
from consortium.server.services.agent_handlers_service import AgentHandlersService
from consortium.server.services.event_hooks_service import EventHooksService
from consortium.server.services.plugins_service import PluginsService
from consortium.server.utils.collection_utils import filter_sort_and_page_items

# The filtering, sorting and paging of every list that is served from memory. The services
# only tell it what to read from their items, so its cases are tested here alone.


def _item(number: int, name: str, note: str | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        item_id=uuid.UUID(f"{number:08x}-0000-4000-8000-000000000000"),
        name=name,
        note=note,
    )


# Given out of the order of their IDs and names. "beta" and "Beta" tie.
_DELTA = _item(number=0x10, name="delta", note="100% done")
_BETA_HIGH = _item(number=0xAB, name="Beta", note="a_b")
_ALPHA = _item(number=0x30, name="alpha")
_BETA_LOW = _item(number=0x20, name="beta", note="axb")
_ITEMS = [_DELTA, _BETA_HIGH, _ALPHA, _BETA_LOW]


def _query(
    ids=None,
    id_prefix=None,
    search=None,
    sort="name",
    limit=None,
    offset=None,
) -> list[SimpleNamespace]:
    return filter_sort_and_page_items(
        items=_ITEMS,
        get_id=lambda item: item.item_id,
        get_search_texts=lambda item: (item.name, item.note),
        sort_keys={"name": lambda item: item.name},
        ids=ids,
        id_prefix=id_prefix,
        search=search,
        sort=sort,
        limit=limit,
        offset=offset,
    )


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ({}, [_ALPHA, _BETA_LOW, _BETA_HIGH, _DELTA]),
        # The IDs of a tie are reversed too.
        ({"sort": "-name"}, [_DELTA, _BETA_HIGH, _BETA_LOW, _ALPHA]),
        ({"ids": [_DELTA.item_id, str(_ALPHA.item_id).upper()]}, [_ALPHA, _DELTA]),
        (
            {"ids": [_ALPHA.item_id, _ALPHA.item_id, uuid.uuid4(), "not-a-uuid"]},
            [_ALPHA],
        ),
        ({"ids": []}, []),
        ({"ids": ["not-a-uuid"]}, []),
        ({"id_prefix": "000000AB"}, [_BETA_HIGH]),
        ({"id_prefix": "000000ab-0000-4"}, [_BETA_HIGH]),
        ({"id_prefix": "000000ab00004"}, [_BETA_HIGH]),
        ({"id_prefix": str(_DELTA.item_id)}, [_DELTA]),
        ({"id_prefix": "xyz"}, []),
        ({"id_prefix": "0" * 33}, []),
        ({"search": "ET"}, [_BETA_LOW, _BETA_HIGH]),
        ({"search": "DONE"}, [_DELTA]),
        ({"search": "%"}, [_DELTA]),
        ({"search": "a_b"}, [_BETA_HIGH]),
        ({"search": "none"}, []),
        ({"limit": 2}, [_ALPHA, _BETA_LOW]),
        ({"offset": 3}, [_DELTA]),
        ({"limit": 2, "offset": 1}, [_BETA_LOW, _BETA_HIGH]),
        ({"offset": 4}, []),
        # Filtered, then sorted, then paged.
        (
            {"search": "a", "sort": "-name", "limit": 2, "offset": 1},
            [
                _BETA_HIGH,
                _BETA_LOW,
            ],
        ),
        (
            {"ids": [_DELTA.item_id, _ALPHA.item_id], "search": "delta", "limit": 1},
            [_DELTA],
        ),
    ],
)
def test_items_are_filtered_then_sorted_then_paged(query, expected):
    assert _query(**query) == expected


@pytest.mark.parametrize(
    ("query", "parameter"),
    [({"limit": 0}, "limit"), ({"offset": -1}, "offset")],
)
def test_an_invalid_page_is_refused(query, parameter):
    with pytest.raises(InvalidPageError) as raised:
        _query(**query)

    assert raised.value.detail["parameter"] == parameter


# The services whose items are loaded extensions are wired alike.
@pytest.mark.parametrize(
    ("service_class", "collaborators", "id_name"),
    [
        (
            PluginsService,
            {"plugin_kind": None, "extension_timeouts": None},
            "plugin_id",
        ),
        (EventHooksService, {"event_hook_kind": None}, "event_hook_id"),
        (AgentHandlersService, {"agent_handler_kind": None}, "agent_handler_id"),
    ],
)
def test_extension_lists_search_and_sort_by_label_name_and_description(
    service_class, collaborators, id_name
):
    first, second = (
        SimpleNamespace(
            **{id_name: uuid.uuid4()},
            label=label,
            name=name,
            description=description,
        )
        for label, name, description in (
            ("test.b", "alpha", "second extension"),
            ("test.a", "zulu", "first extension"),
        )
    )
    registry = SimpleNamespace(get_extensions=lambda kind: [first, second])
    service = service_class(extension_registry=registry, **collaborators)

    for filters, expected in (
        ({}, [second, first]),
        ({"search": "TEST.A"}, [second]),
        ({"search": "alpha"}, [first]),
        ({"search": "first"}, [second]),
        ({"sort": "-label"}, [first, second]),
        ({"sort": "name"}, [first, second]),
        ({"ids": [getattr(first, id_name)]}, [first]),
        ({"id_prefix": str(getattr(second, id_name))}, [second]),
        ({"limit": 1, "offset": 1}, [first]),
    ):
        assert service.get_all(**filters) == expected, filters
