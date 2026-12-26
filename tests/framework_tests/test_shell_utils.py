import asyncio
import contextlib
import pathlib
import sys

import pytest

from consortium.framework.utils.shell_utils import (
    run_and_stream_command,
    run_command,
)

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def _python(code: str, *arguments: str) -> tuple[str, ...]:
    return (sys.executable, "-c", code, *arguments)


# Says that it runs, and then that it still does if nothing has ended it.
_LINGER = (
    "import pathlib, sys, time; print('running', flush=True); "
    "pathlib.Path(sys.argv[1]).touch(); time.sleep(1); "
    "pathlib.Path(sys.argv[2]).touch(); time.sleep(20)"
)


# The same from a process that the command starts, which holds on to its output.
_LINGER_IN_A_CHILD = (
    "import subprocess, sys; "
    "subprocess.run([sys.executable, '-c', 'import time; time.sleep(8)'])"
)


async def _until_exists(path: pathlib.Path) -> None:
    while not path.exists():
        await asyncio.sleep(0.02)


async def test_cancelling_a_command_ends_its_process(tmp_path):
    started, survived = tmp_path / "started", tmp_path / "survived"
    command = asyncio.create_task(
        run_command(*_python(_LINGER, str(started), str(survived)))
    )
    async with asyncio.timeout(15):
        await _until_exists(started)
        command.cancel()
        with pytest.raises(asyncio.CancelledError):
            await command

    await asyncio.sleep(1.2)
    assert not survived.exists()


async def test_closing_a_streamed_command_ends_its_process(tmp_path):
    started, survived = tmp_path / "started", tmp_path / "survived"

    async with (
        asyncio.timeout(15),
        contextlib.aclosing(
            run_and_stream_command(*_python(_LINGER, str(started), str(survived)))
        ) as lines,
    ):
        async for line in lines:
            assert line == "running"
            break

    await asyncio.sleep(1.2)
    assert not survived.exists()


async def test_a_cancelled_command_does_not_wait_for_what_it_started():
    async with asyncio.timeout(6):
        with pytest.raises(TimeoutError):
            async with asyncio.timeout(1):
                await run_command(*_python(_LINGER_IN_A_CHILD))


async def test_output_that_is_not_utf_8_is_returned_with_the_exit_code():
    code = "import sys; sys.stdout.buffer.write(b'caf\\xe9'); sys.stdout.flush(); sys.exit(3)"

    output = await run_command(*_python(code))
    lines = [line async for line in run_and_stream_command(*_python(code))]

    assert (output.return_code, output.stdout) == (3, "caf\ufffd")
    assert lines == ["caf\ufffd"]


async def test_lines_of_any_length_are_streamed():
    code = "print('a' * 200_000); print(); print('b\\u00e9'); print('c', end='')"

    lines = [
        line
        async for line in run_and_stream_command(
            *_python(code), env={"PYTHONIOENCODING": "utf-8"}
        )
    ]

    assert lines == ["a" * 200_000, "", "b\u00e9", "c"]
