import asyncio
import os
import shlex
import subprocess

import pytest

from consortium.client.commands.core_commands.exec import ExecCommand
from consortium.client.models.context_models import DisconnectedContext
from consortium.client.models.interpreter_signal_models import ContinueSignal
from consortium.client.models.repl_state_model import ReplState
from consortium.client.repl_interface.lexer import tokenize

pytestmark = pytest.mark.anyio


class _ShellProcess:
    # A child process that exits once released; released at once unless a test holds it.
    def __init__(self) -> None:
        self.returncode: int | None = None
        self.terminated = False
        self.waiting = asyncio.Event()
        self.released = asyncio.Event()
        self.released.set()

    def terminate(self) -> None:
        self.terminated = True

    async def wait(self) -> int:
        self.waiting.set()
        await self.released.wait()
        self.returncode = -15 if self.terminated else 0
        return self.returncode


class _Shell:
    def __init__(self) -> None:
        self.commands: list[str] = []
        self.process = _ShellProcess()

    async def create_subprocess_shell(self, command: str) -> _ShellProcess:
        self.commands.append(command)
        return self.process


# The operating system's shell, the process boundary `exec` crosses. Records each
# command line it is given and hands back one controllable child process.
@pytest.fixture
def shell(monkeypatch) -> _Shell:
    fake = _Shell()
    monkeypatch.setattr(
        asyncio, "create_subprocess_shell", fake.create_subprocess_shell
    )
    return fake


def _context(raw_input: str, arguments: list[str] | None = None) -> DisconnectedContext:
    # `arguments` stands in for an alias expansion, which differs from the raw input.
    resolved_arguments = (
        tokenize(raw_input).tokens[1:] if arguments is None else arguments
    )
    return DisconnectedContext(
        command="exec",
        arguments=resolved_arguments,
        parsed_args=ExecCommand().parse_arguments(resolved_arguments),
        raw_input=raw_input,
        repl_state=ReplState(),
    )


@pytest.mark.parametrize(
    ("raw_input", "command_line"),
    [
        ("exec echo Hello, world!", "echo Hello, world!"),
        # Quotes, runs of spaces and pipes reach the shell verbatim.
        ('exec echo "a   b" | cat', 'echo "a   b" | cat'),
        # A leading -- separator is not part of the command.
        ('exec -- echo -n "hi  there"', 'echo -n "hi  there"'),
    ],
)
async def test_typed_commands_reach_the_shell_verbatim(shell, raw_input, command_line):
    signal = await ExecCommand().run(_context(raw_input))

    assert shell.commands == [command_line]
    assert shell.process.returncode == 0
    assert isinstance(signal, ContinueSignal)


@pytest.mark.parametrize(
    ("os_name", "expected"),
    [
        ("posix", shlex.join(["ls", "-la", "/tmp/my dir"])),
        ("nt", subprocess.list2cmdline(["ls", "-la", "/tmp/my dir"])),
    ],
)
async def test_alias_expanded_arguments_are_quoted_for_the_platform_shell(
    shell, monkeypatch, os_name, expected
):
    monkeypatch.setattr(os, "name", os_name)

    await ExecCommand().run(
        _context(r"ll /tmp/my\ dir", arguments=["ls", "-la", "/tmp/my dir"])
    )

    assert shell.commands == [expected]


async def test_cancelling_terminates_the_child_and_waits_for_it_to_exit(shell):
    shell.process.released.clear()
    run = asyncio.create_task(ExecCommand().run(_context("exec sleep 60")))
    await shell.process.waiting.wait()

    run.cancel()
    # Yield so the cancelled command reaches its cleanup and waits on the child.
    await asyncio.sleep(0)
    await asyncio.sleep(0)

    assert shell.process.terminated
    assert not run.done()

    shell.process.released.set()
    with pytest.raises(asyncio.CancelledError):
        await run
    assert shell.process.returncode is not None


async def test_other_tasks_run_while_the_child_is_running(shell):
    shell.process.released.clear()
    run = asyncio.create_task(ExecCommand().run(_context("exec echo concurrent")))
    await shell.process.waiting.wait()

    async def release_the_child() -> None:
        shell.process.released.set()

    await asyncio.create_task(release_the_child())

    assert isinstance(await asyncio.wait_for(run, 5), ContinueSignal)
