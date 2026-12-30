import re
import uuid
from collections.abc import Collection, Mapping, Sequence
from typing import Any

from sqlalchemy import Select, bindparam, or_
from sqlalchemy.sql import ColumnElement
from sqlalchemy.sql.elements import SQLCoreOperations

from consortium.server.utils.uuid_utils import uuid_prefix_bounds


# Adds the parameters that every list takes to a select that holds the type's own filters:
# the rows are filtered, then sorted by `sort` with the ID breaking ties, then paged. None
# when no row can match, so that no query is needed.
def filter_sort_and_page[SelectT: Select[Any]](
    statement: SelectT,
    id_column: SQLCoreOperations[uuid.UUID],
    search_columns: Sequence[SQLCoreOperations[Any]],
    sort_columns: Mapping[str, SQLCoreOperations[Any] | ColumnElement[Any]],
    ids: Collection[uuid.UUID] | None,
    id_prefix: str | None,
    search: str | None,
    sort: str,
    limit: int | None,
    offset: int | None,
) -> SelectT | None:
    if ids is not None:
        if not ids:
            return None
        # Written into the statement: there is no maximum, and both databases limit the
        # number of bound parameters.
        statement = statement.where(
            id_column.in_(
                bindparam(
                    key="ids", value=list(ids), expanding=True, literal_execute=True
                )
            )
        )
    if id_prefix is not None:
        bounds = uuid_prefix_bounds(prefix=id_prefix)
        if bounds is None:
            return None
        statement = statement.where(id_column.between(*bounds))
    if search is not None:
        # No stored text holds a NUL on PostgreSQL, and SQLite would search for only what
        # comes before it. None holds an unpaired surrogate either, which neither
        # database can be sent.
        if re.search(r"[\x00\ud800-\udfff]", search):
            return None
        statement = statement.where(
            or_(
                *(
                    column.icontains(search, autoescape=True)
                    for column in search_columns
                )
            )
        )
    order = (sort_columns[sort.removeprefix("-")], id_column)
    if sort.startswith("-"):
        order = tuple(column.desc() for column in order)
    return statement.order_by(*order).limit(limit).offset(offset)
