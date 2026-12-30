import json
import re
import uuid
from collections.abc import Callable, Collection
from dataclasses import replace

from pydantic import JsonValue
from sqlalchemy import delete, func, select
from sqlalchemy.orm.attributes import flag_modified
from sqlalchemy.orm.exc import StaleDataError

from consortium.api.models.stage_models import StageSort
from consortium.framework._core.utils import utc_now
from consortium.server.database.collection_queries import filter_sort_and_page
from consortium.server.database.database_models import StageDBModel
from consortium.server.database.sessions import BaseDatabase
from consortium.server.objects.stage_objects import StageRecord, StageRefusal

# Marks an argument of `update` that was not given, since `None` clears the field.
MISSING = sentinel("MISSING")


# PostgreSQL refuses a NUL byte in a text column.
def _storable_text(text: str) -> str:
    return text.replace("\x00", "\ufffd")


# A stable serialization for equality, so a JSON type change Python treats as equal
# (1 vs True, 0 vs False) is still detected as a change.
def _json_key(value: object) -> str:
    return json.dumps(value, sort_keys=True)


# Stores the hosted stages. Every write is one transaction with the row locked, so that
# calls which arrive together cannot overwrite each other or pass the download limit.
class StagesDatabase(BaseDatabase):
    async def create(self, record: StageRecord) -> StageRecord:
        record = replace(
            record,
            name=_storable_text(record.name),
            description=_storable_text(record.description),
        )
        async with self._session(action="create the stage", write=True) as session:
            row = StageDBModel.from_record(record=record)
            session.add(row)
            await session.flush()
            return row.to_record()

    async def find(self, stage_id: uuid.UUID) -> StageRecord | None:
        async with self._session(action="get the stage by ID") as session:
            row = await session.get(StageDBModel, stage_id)
            return row.to_record() if row is not None else None

    async def find_by_key(self, key: str) -> StageRecord | None:
        # A key comes from a request and can hold what no stored key does, and what a
        # database cannot be sent.
        if re.search(r"[\x00\ud800-\udfff]", key):
            return None
        async with self._session(action="get the stage by key") as session:
            row = (
                await session.scalars(
                    select(StageDBModel).where(StageDBModel.key == key)
                )
            ).one_or_none()
            return row.to_record() if row is not None else None

    async def get_all(
        self,
        resource_id: uuid.UUID | None = None,
        enabled: bool | None = None,
        ids: Collection[uuid.UUID] | None = None,
        id_prefix: str | None = None,
        search: str | None = None,
        sort: StageSort = "datetime_created",
        limit: int | None = None,
        offset: int | None = None,
    ) -> list[StageRecord]:
        statement = select(StageDBModel)
        if resource_id is not None:
            statement = statement.where(StageDBModel.resource_id == resource_id)
        if enabled is not None:
            statement = statement.where(StageDBModel.enabled == enabled)
        statement = filter_sort_and_page(
            statement=statement,
            id_column=StageDBModel.stage_id,
            search_columns=[
                StageDBModel.name,
                StageDBModel.description,
                StageDBModel.key,
            ],
            sort_columns={
                "datetime_created": StageDBModel.datetime_created,
                "name": func.lower(StageDBModel.name),
            },
            ids=ids,
            id_prefix=id_prefix,
            search=search,
            sort=sort,
            limit=limit,
            offset=offset,
        )
        if statement is None:
            return []

        async with self._session(action="get all stages") as session:
            rows = (await session.scalars(statement)).all()
            return [row.to_record() for row in rows]

    # Runs `change` on the locked row and commits what it did. None when there is no
    # such stage.
    async def _change_row[T](
        self,
        stage_id: uuid.UUID,
        action: str,
        change: Callable[[StageDBModel], T],
    ) -> T | None:
        try:
            async with self._session(action=action, write=True) as session:
                row = await session.get(StageDBModel, stage_id, with_for_update=True)
                if row is None:
                    return None
                return change(row)
        except StaleDataError:
            return None

    async def update(
        self,
        stage_id: uuid.UUID,
        name: str | None = None,
        description: str | None = None,
        key: str | None | MISSING = MISSING,
        allowed_listener_ids: frozenset[uuid.UUID] | None | MISSING = MISSING,
        max_downloads: int | None | MISSING = MISSING,
        enabled: bool | None = None,
        reset_download_count: bool = False,
        stage_data: dict[str, JsonValue] | None = None,
    ) -> tuple[StageRecord | None, bool]:
        def change(row: StageDBModel) -> tuple[StageRecord, bool]:
            values = {}
            if name is not None:
                values["name"] = _storable_text(name)
            if description is not None:
                values["description"] = _storable_text(description)
            if key is not MISSING:
                values["key"] = key
            if allowed_listener_ids is not MISSING:
                values["allowed_listener_ids"] = (
                    None
                    if allowed_listener_ids is None
                    else sorted(str(value) for value in allowed_listener_ids)
                )
            if max_downloads is not MISSING:
                values["max_downloads"] = max_downloads
            if enabled is not None:
                values["enabled"] = enabled

            changed = False
            for column, value in values.items():
                if getattr(row, column) != value:
                    setattr(row, column, value)
                    changed = True
            if reset_download_count:
                # Also with nothing counted yet: a delivery being built must not be
                # given back after the reset.
                row.reset_generation += 1
                if row.download_count != 0:
                    row.download_count = 0
                    changed = True
            if stage_data is not None and _json_key(row.stage_data) != _json_key(
                stage_data
            ):
                row.stage_data = stage_data
                # SQLAlchemy skips a value equal to the old one, as 1 is to True.
                flag_modified(row, "stage_data")
                changed = True
            return row.to_record(), changed

        result = await self._change_row(
            stage_id=stage_id, action="update the stage", change=change
        )
        return (None, False) if result is None else result

    async def delete(self, stage_id: uuid.UUID) -> StageRecord | None:
        async with self._session(action="delete the stage", write=True) as session:
            row = await session.get(StageDBModel, stage_id, with_for_update=True)
            if row is None:
                return None
            record = row.to_record()
            await session.execute(
                delete(StageDBModel).where(StageDBModel.stage_id == stage_id)
            )
            return record

    # Counts a download before its content is built, unless it is refused. None when
    # there is no such stage.
    async def reserve_download(
        self, stage_id: uuid.UUID, listener_id: uuid.UUID | None
    ) -> tuple[StageRecord, StageRefusal | None] | None:
        def change(row: StageDBModel) -> tuple[StageRecord, StageRefusal | None]:
            refusal = row.to_record().refusal(listener_id=listener_id)
            if refusal is None:
                row.download_count += 1
            return row.to_record(), refusal

        return await self._change_row(
            stage_id=stage_id, action="reserve a stage download", change=change
        )

    # Checks again what an operator can have changed while the content was built.
    # `reset_generation` is the one the download was reserved in. A refusal gives the
    # download back. None when the stage was deleted meanwhile.
    async def confirm_download(
        self,
        stage_id: uuid.UUID,
        listener_id: uuid.UUID | None,
        reset_generation: int,
    ) -> tuple[StageRecord, StageRefusal | None] | None:
        def change(row: StageDBModel) -> tuple[StageRecord, StageRefusal | None]:
            holds_download = row.reset_generation == reset_generation
            record = row.to_record()
            if holds_download:
                # The download already counted is this one, so the limit does not
                # apply to it again.
                record = replace(record, download_count=0)
            refusal = record.refusal(listener_id=listener_id)
            if refusal is not None:
                if holds_download:
                    row.download_count -= 1
            else:
                # After a reset, the delivery counts toward the new total.
                if not holds_download:
                    row.download_count += 1
                row.datetime_last_served = utc_now()
            return row.to_record(), refusal

        return await self._change_row(
            stage_id=stage_id, action="confirm a stage download", change=change
        )

    async def release_download(
        self, stage_id: uuid.UUID, reset_generation: int
    ) -> None:
        def change(row: StageDBModel) -> None:
            # A reset since the reservation already dropped this download.
            if row.reset_generation == reset_generation:
                row.download_count -= 1

        await self._change_row(
            stage_id=stage_id, action="release a stage download", change=change
        )
