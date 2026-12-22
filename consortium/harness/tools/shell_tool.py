"""The shell tool for the harness agent.

Each command gets a new shell: PowerShell on Windows, bash or sh elsewhere. A command
is not confined to the workspace it starts in, so none counts as safe; the limits here
stop one that hangs, floods its output or leaves processes behind.
"""

import asyncio
import os
import re
import shutil
import signal
import subprocess
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import IO, Any

from langchain.tools import BaseTool, tool

from consortium.harness.permissions.policy import Classification, Risk
from consortium.harness.permissions.tagging import risk

if os.name == "nt":
    from consortium.harness.tools.windows_job import WindowsJob

_MAX_OUTPUT_CHARS = 16_000
# What a command may write before it is stopped, so it cannot fill the disk.
_MAX_OUTPUT_BYTES = 20 * 1024 * 1024
_POLL_SECONDS = 0.1

_SECRET_VARIABLE = re.compile(
    r"key|token|secret|passw|_pwd|credential|cookie|authorization|auth_config"
    r"|database_url",
    re.IGNORECASE,
)

# A safety net for obvious disasters, not a boundary: a command can be written in ways
# no pattern catches, which is why every other command still needs approval.
_FORBIDDEN_COMMANDS = (
    (
        re.compile(
            r"\b(?:rm|rmdir|rd|ri|del|erase|remove-item)\b[^;&|\n]*\s[\"']?"
            r"(?:/|~|\$\{?HOME\}?|\$env:(?:USERPROFILE|HOME|SystemDrive)|[a-z]:)"
            r"[\\/]*\*?[\"']?(?=\s|$|[;&|)}])",
            re.IGNORECASE,
        ),
        "It deletes a whole drive or home folder.",
    ),
    (
        re.compile(
            r"\bmkfs\b|\bdd\b[^;&|\n]*\bof=/dev/|>\s*/dev/(?:sd|nvme|vd|disk)"
            r"|\bformat(?:\.com)?\s+[a-z]:|\bdiskpart\b"
            r"|\b(?:format-volume|clear-disk|initialize-disk)\b",
            re.IGNORECASE,
        ),
        "It overwrites a disk.",
    ),
    (re.compile(r":\s*\(\)\s*\{.*:\s*\|\s*:"), "It is a fork bomb."),
    (
        re.compile(r"--dangerously-skip-permissions"),
        "It starts an agent without permission checks.",
    ),
)


def classify_command(args: Mapping[str, Any]) -> Classification:
    for pattern, reason in _FORBIDDEN_COMMANDS:
        if pattern.search(args["command"]):
            return Classification(Risk.FORBIDDEN, reason)
    return Classification(
        Risk.RISKY, "A shell command can change anything your account can."
    )


def build_shell_tool(root: Path, timeout_seconds: int) -> BaseTool:
    """Return the tool that runs shell commands, starting in the folder `root`."""
    shell_name, shell = _find_shell()

    @risk(classify_command)
    @tool(
        description=(
            f"Run a {shell_name} command and return its exit code and output (stdout "
            f"and stderr together). It starts in the workspace, {root}. Each command "
            "gets a new shell, so a changed directory or variable does not carry over. "
            f"It cannot read input, and is stopped after {timeout_seconds} seconds, "
            "along with any process it started in the background. Prefer the file "
            "tools for reading, searching and changing files."
        )
    )
    async def run_shell(command: str) -> str:
        # A file rather than a pipe: a pipe stays open for as long as any process the
        # command left behind, and has to be read while the command runs.
        with tempfile.TemporaryFile() as output:
            process = await asyncio.create_subprocess_exec(
                *shell,
                _UTF8_OUTPUT + command if os.name == "nt" else command,
                stdin=subprocess.DEVNULL,
                stdout=output,
                stderr=subprocess.STDOUT,
                cwd=root,
                env=_environment(),
                # A process group on POSIX, so its children can be stopped with it.
                start_new_session=True,
                # A console of its own on Windows, so it cannot disturb the UI's.
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            job = None
            try:
                if os.name == "nt":
                    job = WindowsJob(process.pid)
                stopped = await _wait(
                    process=process, output=output, timeout_seconds=timeout_seconds
                )
            finally:
                # Also when Ctrl-C cancels the call.
                _kill_tree(process=process, job=job)
            await process.wait()
            status = stopped or f"Exit code: {process.returncode}"
            return f"{status}\n{_read_output(output)}"

    return run_shell


# Windows PowerShell writes in the console's old code page otherwise.
_UTF8_OUTPUT = "[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false); "


def _find_shell() -> tuple[str, list[str]]:
    if os.name == "nt":
        options = ["-NoLogo", "-NoProfile", "-NonInteractive", "-Command"]
        pwsh = shutil.which("pwsh")
        if pwsh is not None:
            return "PowerShell 7", [pwsh, *options]
        return "Windows PowerShell 5.1", ["powershell", *options]
    bash = shutil.which("bash")
    return ("bash", [bash, "-c"]) if bash is not None else ("sh", ["/bin/sh", "-c"])


def _environment() -> dict[str, str]:
    """The harness's own, without the variables that look like secrets, such as the
    model provider's API key."""
    kept = {
        name: value
        for name, value in os.environ.items()
        if not _SECRET_VARIABLE.search(name)
    }
    return {**kept, "NO_COLOR": "1", "TERM": "dumb", "GIT_TERMINAL_PROMPT": "0"}


async def _wait(
    process: asyncio.subprocess.Process, output: IO[bytes], timeout_seconds: int
) -> str | None:
    """Wait for the command to end; or say why it has to be stopped."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout_seconds
    while loop.time() < deadline:
        try:
            await asyncio.wait_for(process.wait(), timeout=_POLL_SECONDS)
        except TimeoutError:
            if os.fstat(output.fileno()).st_size > _MAX_OUTPUT_BYTES:
                return "Stopped: it wrote too much output."
        else:
            return None
    return f"Stopped: it was still running after {timeout_seconds} seconds."


# Not async, so that a second Ctrl-C cannot interrupt it halfway.
def _kill_tree(process: asyncio.subprocess.Process, job: WindowsJob | None) -> None:
    if os.name == "nt":
        if job is not None:
            job.kill()
        elif process.returncode is None:
            # It could not be put in a job, just after it started.
            process.kill()
        return
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError, PermissionError:
        # Nothing is left in the group; macOS reports that as a permission error.
        pass


def _read_output(output: IO[bytes]) -> str:
    """The output, without its middle if it is long: errors tend to be at the end."""
    size = output.seek(0, os.SEEK_END)
    output.seek(0)
    if size <= _MAX_OUTPUT_CHARS:
        return output.read().decode("utf-8", errors="replace")
    half = _MAX_OUTPUT_CHARS // 2
    start = output.read(half).decode("utf-8", errors="replace")
    output.seek(size - half)
    end = output.read(half).decode("utf-8", errors="replace")
    return f"{start}\n[{size - 2 * half} bytes cut]\n{end}"
