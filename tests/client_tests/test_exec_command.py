import asyncio
import os
import shlex
import subprocess
from unittest.mock import AsyncMock

import pytest

from consortium.client.commands.core_commands.exec import ExecCommand
from consortium.client.models.context_models import DisconnectedContext
from consortium.client.models.interpreter_signal_models import ContinueSignal
from consortium.client.models.repl_state_model import ReplState
from consortium.client.repl_interface.lexer import tokenize

pytestmark = pytest.mark.anyio


@pytest.fixture(scope="session")
def anyio_backend():
    return "asyncio"


def _build_context(
    command_obj: ExecCommand,
    raw_input: str,
    command: str = "exec",
    arguments: list[str] | None = None,
) -> DisconnectedContext:
    resolved_arguments = (
        tokenize(raw_input).tokens[1:] if arguments is None else arguments
    )
    return DisconnectedContext(
        command=command,
        arguments=resolved_arguments,
        parsed_args=command_obj.parse_arguments(resolved_arguments),
        raw_input=raw_input,
        repl_state=ReplState(),
    )


async def test_direct_exec_passes_single_string_and_returns_continue_signal(
    monkeypatch,
):
    command = ExecCommand()
    process = AsyncMock()
    process.returncode = 0
    process.wait = AsyncMock(return_value=0)
    create_subprocess_shell = AsyncMock(return_value=process)
    monkeypatch.setattr(
        "consortium.client.commands.core_commands.exec.asyncio.create_subprocess_shell",
        create_subprocess_shell,
    )
    context = _build_context(command, "exec echo Hello, world!")

    signal = await command.run(context)

    create_subprocess_shell.assert_awaited_once_with("echo Hello, world!")
    assert isinstance(create_subprocess_shell.call_args.args[0], str)
    process.wait.assert_awaited_once()
    assert isinstance(signal, ContinueSignal)


async def test_direct_exec_preserves_quotes_spaces_and_pipes_verbatim(monkeypatch):
    command = ExecCommand()
    process = AsyncMock()
    process.returncode = 0
    process.wait = AsyncMock(return_value=0)
    create_subprocess_shell = AsyncMock(return_value=process)
    monkeypatch.setattr(
        "consortium.client.commands.core_commands.exec.asyncio.create_subprocess_shell",
        create_subprocess_shell,
    )
    context = _build_context(command, 'exec echo "a   b" | cat')

    await command.run(context)

    create_subprocess_shell.assert_awaited_once_with('echo "a   b" | cat')


async def test_direct_exec_strips_double_dash_separator(monkeypatch):
    command = ExecCommand()
    process = AsyncMock()
    process.returncode = 0
    process.wait = AsyncMock(return_value=0)
    create_subprocess_shell = AsyncMock(return_value=process)
    monkeypatch.setattr(
        "consortium.client.commands.core_commands.exec.asyncio.create_subprocess_shell",
        create_subprocess_shell,
    )
    context = _build_context(command, 'exec -- echo -n "hi  there"')

    await command.run(context)

    create_subprocess_shell.assert_awaited_once_with('echo -n "hi  there"')


@pytest.mark.parametrize(
    ("os_name", "expected"),
    [
        ("posix", shlex.join(["ls", "-la", "/tmp/my dir"])),
        ("nt", subprocess.list2cmdline(["ls", "-la", "/tmp/my dir"])),
    ],
)
async def test_alias_expanded_invocation_formats_command_for_platform(
    monkeypatch, os_name, expected
):
    command = ExecCommand()
    process = AsyncMock()
    process.returncode = 0
    process.wait = AsyncMock(return_value=0)
    create_subprocess_shell = AsyncMock(return_value=process)
    monkeypatch.setattr(
        "consortium.client.commands.core_commands.exec.asyncio.create_subprocess_shell",
        create_subprocess_shell,
    )
    monkeypatch.setattr(os, "name", os_name)
    context = _build_context(
        command,
        raw_input=r"ll /tmp/my\ dir",
        command="exec",
        arguments=["ls", "-la", "/tmp/my dir"],
    )

    await command.run(context)

    create_subprocess_shell.assert_awaited_once_with(expected)


async def test_cancellation_terminates_and_waits_for_child_process(monkeypatch):
    class _FakeProcess:
        def __init__(self) -> None:
            self.returncode: int | None = None
            self.terminated = False
            self.wait_calls = 0
            self.wait_started = asyncio.Event()
            self.allow_cleanup_wait = asyncio.Event()
            self.cleanup_waited = False

        def terminate(self) -> None:
            self.terminated = True

        async def wait(self) -> int:
            self.wait_calls += 1
            if self.wait_calls == 1:
                self.wait_started.set()
                await asyncio.get_running_loop().create_future()
            await self.allow_cleanup_wait.wait()
            self.returncode = -15
            self.cleanup_waited = True
            return self.returncode

    command = ExecCommand()
    process = _FakeProcess()
    create_subprocess_shell = AsyncMock(return_value=process)
    monkeypatch.setattr(
        "consortium.client.commands.core_commands.exec.asyncio.create_subprocess_shell",
        create_subprocess_shell,
    )
    context = _build_context(command, "exec sleep 60")

    run_task = asyncio.create_task(command.run(context))
    await process.wait_started.wait()
    run_task.cancel()
    # Yield so the task enters cleanup and awaits process.wait() before finishing.
    await asyncio.sleep(0)
    await asyncio.sleep(0)

    assert process.terminated
    assert not run_task.done()

    process.allow_cleanup_wait.set()
    with pytest.raises(asyncio.CancelledError):
        await run_task

    assert process.cleanup_waited
    assert process.wait_calls == 2


async def test_concurrent_asyncio_task_runs_while_waiting_on_subprocess(monkeypatch):
    class _FakeProcess:
        def __init__(self) -> None:
            self.returncode: int | None = None
            self.wait_started = asyncio.Event()
            self.release_process = asyncio.Event()

        async def wait(self) -> int:
            self.wait_started.set()
            await self.release_process.wait()
            self.returncode = 0
            return 0

    command = ExecCommand()
    process = _FakeProcess()
    create_subprocess_shell = AsyncMock(return_value=process)
    monkeypatch.setattr(
        "consortium.client.commands.core_commands.exec.asyncio.create_subprocess_shell",
        create_subprocess_shell,
    )
    context = _build_context(command, "exec echo concurrent")

    run_task = asyncio.create_task(command.run(context))
    await process.wait_started.wait()

    ran_concurrently = False

    async def concurrent_task() -> None:
        nonlocal ran_concurrently
        ran_concurrently = True
        process.release_process.set()

    await asyncio.create_task(concurrent_task())
    signal = await run_task

    assert ran_concurrently
    assert isinstance(signal, ContinueSignal)
