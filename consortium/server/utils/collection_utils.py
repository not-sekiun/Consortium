import uuid
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from typing import Any

from consortium.framework.service_exceptions.collection_service_exceptions import (
    InvalidPageError,
)
from consortium.server.utils.uuid_utils import parse_uuids, uuid_prefix_bounds


def check_page(limit: int | None, offset: int | None) -> None:
    if limit is not None and limit < 1:
        raise InvalidPageError(parameter="limit", minimum=1)
    if offset is not None and offset < 0:
        raise InvalidPageError(parameter="offset", minimum=0)


# The counterpart of `filter_sort_and_page` for the types that are served from memory: the
# items are filtered, then sorted by `sort` with the ID breaking ties, then paged. Without
# a `sort` they keep the order they are given in. Text is searched and sorted by its
# lowercase value, and a search text that is `None` holds nothing. The answers are those
# of the database, except that a NUL or an unpaired surrogate in `search` is looked for: a
# value in memory can hold one.
def filter_sort_and_page_items[ItemT](
    items: Iterable[ItemT],
    get_id: Callable[[ItemT], uuid.UUID],
    get_search_texts: Callable[[ItemT], Sequence[str | None]],
    sort_keys: Mapping[str, Callable[[ItemT], Any]],
    ids: Collection[str | uuid.UUID] | None,
    id_prefix: str | None,
    search: str | None,
    sort: str | None,
    limit: int | None,
    offset: int | None,
) -> list[ItemT]:
    check_page(limit=limit, offset=offset)
    matches = list(items)
    if ids is not None:
        wanted_ids = set(parse_uuids(values=ids))
        matches = [item for item in matches if get_id(item) in wanted_ids]
    if id_prefix is not None:
        bounds = uuid_prefix_bounds(prefix=id_prefix)
        if bounds is None:
            return []
        lowest, highest = bounds
        matches = [item for item in matches if lowest <= get_id(item) <= highest]
    if search is not None:
        wanted_text = search.lower()
        matches = [
            item
            for item in matches
            if any(
                text is not None and wanted_text in text.lower()
                for text in get_search_texts(item)
            )
        ]
    if sort is not None:
        get_sort_value = sort_keys[sort.removeprefix("-")]

        def sort_key(item: ItemT) -> tuple[Any, uuid.UUID]:
            value = get_sort_value(item)
            if isinstance(value, str):
                value = value.lower()
            return value, get_id(item)

        matches.sort(key=sort_key, reverse=sort.startswith("-"))
    return matches[offset:][:limit]
