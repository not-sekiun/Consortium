import asyncio
import uuid
from collections.abc import Mapping

import pytest
from pydantic import JsonValue

from consortium.api.models.enums import EventLogEntryType
from consortium.api.models.event_log_models import EventLogModel
from consortium.framework._core.event_logging.event_log import EventLog
from consortium.framework._core.event_logging.event_log_records import (
    CurrentProgress,
    EventLogEntry,
    EventLogPage,
)
from consortium.framework._core.event_logging.event_logger import EventLogger

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend():
    return "asyncio"


class _RecordingSystemLogger:
    def __init__(self) -> None:
        self.records: list[tuple[str, str]] = []

    def log(self, level: str, message: str) -> None:
        self.records.append((level, message))


class _CustomAsyncStore:
    # Minimal EventLogStore implementation independent of EventLog to verify that
    # EventLogger only depends on the store protocol.
    def __init__(self, subject_id: uuid.UUID) -> None:
        self.subject_id = subject_id
        self.entries: list[EventLogEntry] = []
        self.progress: CurrentProgress | None = None

    async def append(
        self,
        event_type: EventLogEntryType,
        message: str,
        data: Mapping[str, JsonValue] | None = None,
    ) -> None:
        await asyncio.sleep(0)
        entry = EventLogEntry(
            sequence=len(self.entries),
            event_type=event_type,
            message=message,
            data=dict(data) if data is not None else {},
        )
        self.entries.append(entry)

    async def update_progress(
        self,
        message: str | None = None,
        percent_complete: float = 0.0,
        data: Mapping[str, JsonValue] | None = None,
    ) -> None:
        await asyncio.sleep(0)
        self.progress = CurrentProgress(
            percent_complete=percent_complete,
            message=message,
            data=dict(data) if data is not None else {},
        )

    async def clear_progress(self) -> None:
        await asyncio.sleep(0)
        self.progress = None

    async def read_page(
        self,
        limit: int = 10,
        offset: int | None = None,
        include_entries: bool = True,
    ) -> EventLogPage:
        await asyncio.sleep(0)
        if not include_entries or limit <= 0:
            entries: tuple[EventLogEntry, ...] = ()
        elif offset is None:
            entries = tuple(self.entries[-limit:])
        elif offset < 0:
            start = max(0, len(self.entries) + offset)
            entries = tuple(self.entries[start : start + limit])
        else:
            entries = tuple(self.entries[offset : offset + limit])
        return EventLogPage(
            current_progress=self.progress,
            total_count=len(self.entries),
            entries=entries,
        )


class _FailingAppendStore(_CustomAsyncStore):
    async def append(
        self,
        event_type: EventLogEntryType,
        message: str,
        data: Mapping[str, JsonValue] | None = None,
    ) -> None:
        raise RuntimeError("store unavailable")


@pytest.mark.parametrize(
    ("method_name", "expected_type", "expected_level"),
    [
        ("success", EventLogEntryType.SUCCESS, "SUCCESS"),
        ("failure", EventLogEntryType.FAILURE, "ERROR"),
        ("info", EventLogEntryType.INFO, "INFO"),
        ("warning", EventLogEntryType.WARNING, "WARNING"),
        ("error", EventLogEntryType.ERROR, "CRITICAL"),
        ("artifact", EventLogEntryType.ARTIFACT, "INFO"),
    ],
)
async def test_typed_methods_record_entry_and_mirror_at_mapped_level(
    method_name: str,
    expected_type: EventLogEntryType,
    expected_level: str,
):
    subject_id = uuid.uuid4()
    system_logger = _RecordingSystemLogger()
    event_logger = EventLogger(
        store=EventLog(subject_id=subject_id),
        system_logger=system_logger,
    )

    await getattr(event_logger, method_name)(
        message=f"recorded {method_name}",
        data={"key": "value"},
    )

    assert event_logger.subject_id == subject_id
    (entry,) = await event_logger.get_events()
    assert entry.sequence == 0
    assert entry.event_type is expected_type
    assert entry.message == f"recorded {method_name}"
    assert entry.data == {"key": "value"}
    assert await event_logger.get_total_count() == 1
    assert system_logger.records == [(expected_level, f"recorded {method_name}")]


async def test_mirror_to_logger_default_and_per_call_override():
    system_logger = _RecordingSystemLogger()
    event_logger = EventLogger(
        store=EventLog(subject_id=uuid.uuid4()),
        system_logger=system_logger,
        mirror_to_logger=False,
    )

    await event_logger.info(message="silent by default")
    await event_logger.warning(message="forced on", mirror_to_logger=True)
    event_logger.mirror_to_logger = True
    await event_logger.error(message="forced off", mirror_to_logger=False)

    assert await event_logger.get_total_count() == 3
    assert system_logger.records == [("WARNING", "forced on")]


async def test_failed_store_append_does_not_mirror_to_system_logger():
    system_logger = _RecordingSystemLogger()
    event_logger = EventLogger(
        store=_FailingAppendStore(subject_id=uuid.uuid4()),
        system_logger=system_logger,
    )

    with pytest.raises(RuntimeError, match="store unavailable"):
        await event_logger.info(message="must not mirror")

    assert system_logger.records == []


async def test_progress_replaces_clears_validates_and_is_excluded_from_count():
    event_logger = EventLogger(store=EventLog(subject_id=uuid.uuid4()))

    await event_logger.update_progress(
        message="quarter done",
        percent_complete=25,
        data={"step": 1},
    )
    first = await event_logger.get_current_progress()
    assert first is not None
    assert first.message == "quarter done"
    assert first.data == {"step": 1}
    assert isinstance(first.percent_complete, float)
    assert first.percent_complete == 25.0
    assert await event_logger.get_total_count() == 0
    assert await event_logger.get_events() == []

    await event_logger.update_progress(message="almost done", percent_complete=75.5)
    second = await event_logger.get_current_progress()
    assert second is not None
    assert second.message == "almost done"
    assert second.data == {}

    # Invalid progress leaves the existing snapshot intact.
    with pytest.raises(ValueError):
        await event_logger.update_progress(percent_complete=101.0)
    with pytest.raises(ValueError):
        await event_logger.update_progress(percent_complete=-1.0)
    assert await event_logger.get_current_progress() == second

    await event_logger.clear_progress()
    assert await event_logger.get_current_progress() is None
    assert await event_logger.get_total_count() == 0


async def test_empty_log_page_and_json_match_wire_model():
    event_logger = EventLogger(store=EventLog(subject_id=uuid.uuid4()))

    page = await event_logger.get_page(limit=10, offset=None)
    assert page == EventLogPage(current_progress=None, total_count=0, entries=())

    payload = await event_logger.to_json(limit=10, offset=None)
    model = EventLogModel.model_validate(payload)
    assert model.current_progress is None
    assert model.total_count == 0
    assert model.entries == []


@pytest.mark.parametrize(
    ("limit", "offset", "expected_sequences"),
    [
        (3, None, [7, 8, 9]),
        (20, None, list(range(10))),
        (3, 2, [2, 3, 4]),
        (3, 50, []),
        (2, -3, [7, 8]),
        (3, -50, [0, 1, 2]),
        (0, None, []),
        (0, 0, []),
    ],
)
async def test_pagination_semantics_for_tail_positive_negative_and_zero_limit(
    limit: int,
    offset: int | None,
    expected_sequences: list[int],
):
    event_logger = EventLogger(store=EventLog(subject_id=uuid.uuid4()))
    for index in range(10):
        await event_logger.info(message=f"entry {index}")

    events = await event_logger.get_events(limit=limit, offset=offset)
    assert [entry.sequence for entry in events] == expected_sequences

    payload = await event_logger.to_json(limit=limit, offset=offset)
    model = EventLogModel.model_validate(payload)
    assert model.total_count == 10
    assert [entry.sequence for entry in model.entries] == expected_sequences


async def test_include_entries_false_preserves_progress_and_total_count():
    event_logger = EventLogger(store=EventLog(subject_id=uuid.uuid4()))
    await event_logger.info(message="first")
    await event_logger.info(message="second")
    await event_logger.update_progress(message="halfway", percent_complete=50.0)

    page = await event_logger.get_page(limit=10, offset=None, include_entries=False)
    assert page.total_count == 2
    assert page.entries == ()
    assert page.current_progress is not None
    assert page.current_progress.percent_complete == 50.0

    model = EventLogModel.model_validate(
        await event_logger.to_json(limit=10, offset=None, include_entries=False)
    )
    assert model.total_count == 2
    assert model.entries == []
    assert model.current_progress is not None
    assert model.current_progress.message == "halfway"


async def test_child_logger_shares_store_with_independent_mirroring():
    parent_system_logger = _RecordingSystemLogger()
    child_system_logger = _RecordingSystemLogger()
    parent = EventLogger(
        store=EventLog(subject_id=uuid.uuid4()),
        system_logger=parent_system_logger,
        mirror_to_logger=True,
    )
    child = parent.create_child_logger(system_logger=child_system_logger)
    silent_child = parent.create_child_logger(
        system_logger=child_system_logger,
        mirror_to_logger=False,
    )

    await parent.info(message="from parent")
    await child.success(message="from child")
    await silent_child.warning(message="from silent child")

    entries = await parent.get_events()
    assert [(entry.sequence, entry.message) for entry in entries] == [
        (0, "from parent"),
        (1, "from child"),
        (2, "from silent child"),
    ]
    assert await child.get_events() == entries
    assert parent_system_logger.records == [("INFO", "from parent")]
    assert child_system_logger.records == [("SUCCESS", "from child")]


async def test_event_logger_works_with_custom_event_log_store_implementation():
    subject_id = uuid.uuid4()
    store = _CustomAsyncStore(subject_id=subject_id)
    event_logger = EventLogger(store=store)
    child = event_logger.create_child_logger()

    await event_logger.info(message="parent entry")
    await child.success(message="child entry")
    await event_logger.update_progress(message="working", percent_complete=40.0)

    assert event_logger.subject_id == subject_id
    assert await event_logger.get_total_count() == 2
    assert [entry.message for entry in await event_logger.get_events()] == [
        "parent entry",
        "child entry",
    ]
    assert [
        entry.message for entry in await event_logger.get_events(limit=1, offset=0)
    ] == ["parent entry"]
    model = EventLogModel.model_validate(await event_logger.to_json())
    assert model.total_count == 2
    assert model.current_progress is not None
    assert model.current_progress.percent_complete == 40.0


async def test_in_memory_store_isolates_caller_and_returned_data_mutations():
    event_logger = EventLogger(store=EventLog(subject_id=uuid.uuid4()))

    nested_entry_list: list[JsonValue] = ["a"]
    input_entry_data: dict[str, JsonValue] = {"nested": nested_entry_list}
    await event_logger.info(message="snapshot test", data=input_entry_data)
    nested_entry_list.append("mutated-input")
    (entry,) = await event_logger.get_events()
    returned_entry_list = entry.data["nested"]
    assert isinstance(returned_entry_list, list)
    returned_entry_list.append("mutated-returned")

    nested_progress_list: list[JsonValue] = [1]
    input_progress_data: dict[str, JsonValue] = {"step": nested_progress_list}
    await event_logger.update_progress(
        message="working",
        percent_complete=50.0,
        data=input_progress_data,
    )
    nested_progress_list.append(2)
    progress = await event_logger.get_current_progress()
    assert progress is not None
    returned_progress_list = progress.data["step"]
    assert isinstance(returned_progress_list, list)
    returned_progress_list.append(3)

    (stored_entry,) = await event_logger.get_events()
    assert stored_entry.data == {"nested": ["a"]}
    stored_progress = await event_logger.get_current_progress()
    assert stored_progress is not None
    assert stored_progress.data == {"step": [1]}


# It used to be stored, and then every read of the log failed.
async def test_data_that_is_not_json_is_refused_where_it_is_logged():
    event_logger = EventLogger(store=EventLog(subject_id=uuid.uuid4()))
    data = {"error": OSError("disk is full")}

    with pytest.raises(ValueError):
        await event_logger.error(message="Failed", data=data)
    with pytest.raises(ValueError):
        await event_logger.update_progress(percent_complete=1.0, data=data)

    artifact_id = uuid.uuid4()
    await event_logger.info(message="Saved", data={"id": artifact_id})
    page = await event_logger.to_json()
    assert page["current_progress"] is None
    assert [entry["data"] for entry in page["entries"]] == [{"id": str(artifact_id)}]
