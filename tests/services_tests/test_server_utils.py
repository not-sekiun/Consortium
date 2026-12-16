import asyncio
import os

import pytest

from consortium.framework.utils import atomic_write_bytes
from consortium.server.utils import (
    _background_tasks,
    run_async_background_task,
    wait_for_background_tasks,
)


def test_atomic_write_bytes_writes_data_and_returns_count(tmp_path):
    path = tmp_path / "data.json"

    written = atomic_write_bytes(path, b"hello world")

    assert path.read_bytes() == b"hello world"
    assert written == len(b"hello world")
    # Whatever temporary file the write used is not left behind.
    assert list(tmp_path.iterdir()) == [path]


def test_atomic_write_bytes_leaves_original_intact_on_failure(tmp_path, monkeypatch):
    path = tmp_path / "data.json"
    path.write_bytes(b"original")

    def failing_replace(src, dst):
        raise OSError("replace failed")

    monkeypatch.setattr(os, "replace", failing_replace)

    with pytest.raises(OSError):
        atomic_write_bytes(path, b"new content")

    # The atomic replace never happened, so the original file is untouched.
    assert path.read_bytes() == b"original"


@pytest.mark.anyio
async def test_waiting_for_background_tasks_includes_the_tasks_they_schedule():
    finished = []

    async def second():
        await asyncio.sleep(0)
        finished.append("second")

    async def first():
        await asyncio.sleep(0)
        run_async_background_task(second())
        finished.append("first")

    run_async_background_task(first())

    assert await wait_for_background_tasks(timeout=5) == set()
    assert finished == ["first", "second"]


@pytest.mark.anyio
async def test_waiting_for_background_tasks_gives_up_at_the_timeout():
    release = asyncio.Event()
    earlier_tasks = set(_background_tasks)
    run_async_background_task(release.wait())
    (task,) = _background_tasks - earlier_tasks

    try:
        assert await wait_for_background_tasks(timeout=0.05) == {task}
        # Left running, not cancelled.
        assert not task.done()
    finally:
        release.set()
        await wait_for_background_tasks(timeout=5)


@pytest.mark.anyio
async def test_waiting_for_background_tasks_skips_the_ignored_ones():
    release = asyncio.Event()
    earlier_tasks = set(_background_tasks)
    run_async_background_task(release.wait())
    (task,) = _background_tasks - earlier_tasks

    try:
        assert await wait_for_background_tasks(timeout=5, ignore={task}) == set()
        assert not task.done()
    finally:
        release.set()
        await wait_for_background_tasks(timeout=5)


@pytest.mark.anyio
async def test_a_background_task_can_wait_for_the_others():
    results = []

    async def waiter():
        results.append(await wait_for_background_tasks(timeout=5))

    run_async_background_task(waiter())

    assert await wait_for_background_tasks(timeout=5) == set()
    # It did not wait for itself until the timeout.
    assert results == [set()]
