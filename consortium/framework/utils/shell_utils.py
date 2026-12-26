import asyncio
import pathlib
from collections.abc import AsyncGenerator
from dataclasses import dataclass


# The command is given up on, so what it started must not go on. Only the process itself is
# ended, not those that it started.
async def _kill_if_running(process: asyncio.subprocess.Process) -> None:
    if process.returncode is None:
        process.kill()
        # This also waits for the output to close, which those others may hold open.
        try:
            async with asyncio.timeout(1):
                await process.wait()
        except TimeoutError:
            pass


class AsyncProcess:
    """Asynchronous subprocess wrapper with buffered and streaming execution modes.

    Attributes:
        args: Positional arguments passed to asyncio.create_subprocess_exec().
        kwargs: Keyword arguments passed to asyncio.create_subprocess_exec().
        return_code: Exit status from the most recently completed process, or None
            before completion.
    """

    def __init__(self, *args, **kwargs):
        self.args = args
        self.kwargs = kwargs
        self.return_code: int | None = None

    async def execute(
        self, working_dir: str | pathlib.Path | None = None
    ) -> tuple[str, str]:
        """Run the process and return its buffered standard output and error streams.

        The process is killed if the call is cancelled, by a timeout for example. Bytes
        that are not valid UTF-8 are replaced.

        Args:
            working_dir: Directory in which to execute the process. Applied to the
                spawned process alone, leaving the caller's working directory untouched.

        Returns:
            A tuple containing stripped standard output and standard error text.
        """
        # The working directory is handed to the child process rather than applied
        # with `os.chdir`. The interpreter has a single working directory shared by
        # every coroutine, so changing it here would leak into any concurrently
        # running task and be restored out from under processes that are still
        # spawning.
        process = await asyncio.create_subprocess_exec(
            *self.args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=working_dir,
            **self.kwargs,
        )
        try:
            stdout, stderr = await process.communicate()
        finally:
            await _kill_if_running(process)
        self.return_code = process.returncode

        return (
            stdout.decode(errors="replace").rstrip(),
            stderr.decode(errors="replace").rstrip(),
        )

    async def stream(
        self, working_dir: str | pathlib.Path | None = None
    ) -> AsyncGenerator[str]:
        """Run the process and yield combined standard output and error lines.

        The process is killed if the generator is closed before it ends. Use
        `contextlib.aclosing` to close it when you may stop early. Bytes that are not
        valid UTF-8 are replaced.

        Args:
            working_dir: Directory in which to execute the process. Applied to the
                spawned process alone, leaving the caller's working directory untouched.

        Yields:
            Each output line with trailing newline characters removed.
        """
        # See `execute` for why the working directory is passed to the child process
        # instead of being applied with `os.chdir`.
        process = await asyncio.create_subprocess_exec(
            *self.args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,  # Redirect stderr into stdout so we stream both together
            cwd=working_dir,
            **self.kwargs,
        )

        # `stdout` is only ever `None` when the process was spawned without a pipe for
        # it, which cannot happen here because we always request one above.
        assert process.stdout is not None

        try:
            # Split here, as `readline` refuses a line over the limit of the stream.
            rest = b""
            while chunk := await process.stdout.read(65536):
                *lines, rest = (rest + chunk).split(b"\n")
                for line in lines:
                    yield line.decode(errors="replace").rstrip()
            if rest:
                yield rest.decode(errors="replace").rstrip()

            # Wait for the process to fully exit and get the return code
            self.return_code = await process.wait()
        finally:
            await _kill_if_running(process)


@dataclass(frozen=True)
class AsyncProcessOutput:
    """Buffered output produced by an asynchronous process.

    Attributes:
        return_code: Exit status returned by the process.
        stdout: Standard output emitted by the process.
        stderr: Standard error emitted by the process.
    """

    return_code: int
    stdout: str
    stderr: str


async def run_command(
    *args, working_dir: str | pathlib.Path | None = None, **kwargs
) -> AsyncProcessOutput:
    """Run a command and return its buffered output.

    The process is killed if the call is cancelled, by a timeout for example. Bytes that
    are not valid UTF-8 are replaced.

    Args:
        *args: Positional arguments passed to asyncio.create_subprocess_exec().
        working_dir: Directory in which to execute the command.
        **kwargs: Keyword arguments passed to asyncio.create_subprocess_exec().

    Returns:
        The completed process's exit status, standard output, and standard error.
    """
    async_process = AsyncProcess(*args, **kwargs)
    stdout, stderr = await async_process.execute(working_dir=working_dir)
    return AsyncProcessOutput(
        return_code=async_process.return_code
        if async_process.return_code is not None
        else 0,
        stdout=stdout,
        stderr=stderr,
    )


def run_and_stream_command(
    *args, working_dir: str | pathlib.Path | None = None, **kwargs
) -> AsyncGenerator[str]:
    """Run a command and return an asynchronous iterator over its combined output.

    The process is killed if the generator is closed before it ends. Use
    `contextlib.aclosing` to close it when you may stop early. Bytes that are not valid
    UTF-8 are replaced.

    Args:
        *args: Positional arguments passed to asyncio.create_subprocess_exec().
        working_dir: Directory in which to execute the command.
        **kwargs: Keyword arguments passed to asyncio.create_subprocess_exec().

    Returns:
        An asynchronous generator that yields output lines as they are produced.
    """
    return AsyncProcess(*args, **kwargs).stream(working_dir=working_dir)
