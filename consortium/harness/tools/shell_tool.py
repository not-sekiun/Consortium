"""The shell tools for the harness agent.

Each command gets a new shell: PowerShell on Windows, bash or sh elsewhere. A command
is not confined to the workspace it starts in, so none counts as safe; the limits here
stop one that hangs, floods its output or leaves processes behind.

Commands can also be launched in the background (`background=True`), tracked by a
session-scoped `ShellJobManager`, inspected or stopped via `manage_shell_job`, and
terminated automatically when the harness exits.
"""

import asyncio
import contextlib
import json
import math
import os
import re
import shutil
import signal
import subprocess
import tempfile
import time
import weakref
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import IO, Annotated, Any, Literal

from langchain.tools import BaseTool, ToolException, tool
from pydantic import Field, StrictBool

from consortium.harness.permissions.policy import Classification, Risk
from consortium.harness.permissions.tagging import risk

if os.name == "nt":
    from consortium.harness.tools.windows_job import WindowsJob

_MAX_OUTPUT_CHARS = 16_000
# What a command may write before it is stopped, so it cannot fill the disk.
_MAX_OUTPUT_BYTES = 20 * 1024 * 1024
_POLL_SECONDS = 0.1
_MAX_CONCURRENT_JOBS = 10
_MAX_RETAINED_FINISHED_JOBS = 20
_MAX_JOB_WAIT_SECONDS = 30.0
_STOP_WAIT_SECONDS = 5.0
_CLOSE_WAIT_SECONDS = 3.0
_RMTREE_RETRY_ATTEMPTS = 4
_RMTREE_RETRY_DELAY_SECONDS = 0.05

type ShellJobAction = Literal["list", "output", "stop"]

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
            r"(?<![-\w])(?:rm|rmdir|rd|ri|del|erase|remove-item)\b[^;&|\n]*\s[\"']?"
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
    command = args.get("command")
    if not isinstance(command, str):
        return Classification(Risk.FORBIDDEN, "'command' must be a string.")
    if "\0" in command:
        return Classification(Risk.FORBIDDEN, "'command' has a NUL character.")
    background = args.get("background", False)
    # Use exact type check so `"true"` and `1` cannot bypass rules matching `eq: true`
    # before Pydantic validates the argument.
    if type(background) is not bool:
        return Classification(Risk.FORBIDDEN, "'background' must be a boolean.")
    for pattern, reason in _FORBIDDEN_COMMANDS:
        if pattern.search(command):
            return Classification(Risk.FORBIDDEN, reason)
    if background:
        return Classification(
            Risk.RISKY,
            "It starts a background shell command that keeps running until stopped or "
            "the harness exits; it can change anything your account can.",
        )
    return Classification(
        Risk.RISKY, "A shell command can change anything your account can."
    )


def classify_shell_job(args: Mapping[str, Any]) -> Classification:
    action = args.get("action")
    if action not in ("list", "output", "stop"):
        return Classification(
            Risk.FORBIDDEN, "'action' must be 'list', 'output', or 'stop'."
        )
    if action == "list":
        return Classification(Risk.SAFE, "It lists background shell jobs.")
    job_id = args.get("job_id")
    if not isinstance(job_id, str) or not job_id.strip():
        return Classification(
            Risk.FORBIDDEN, f"'job_id' is required for action {action!r}."
        )
    if action == "output":
        return Classification(
            Risk.SAFE,
            f"It reads status and output of background shell job {job_id!r}.",
        )
    return Classification(
        Risk.SAFE,
        f"It stops background shell job {job_id!r} and its child processes.",
    )


@dataclass
class _KillHandle:
    """Process-tree handle tracked outside `ShellJobManager` for GC/atexit cleanup."""

    process: asyncio.subprocess.Process
    windows_job: Any
    tree_killed: bool = False


@dataclass
class _ShellJob:
    job_id: str
    command: str
    handle: _KillHandle
    log_path: Path
    started_at: str
    status: Literal["running", "exited", "stopped"] = "running"
    exit_code: int | None = None
    ended_at: str | None = None
    ended_order: int = 0
    stop_reason: str | None = None
    done: asyncio.Event = field(default_factory=asyncio.Event)
    monitor_task: asyncio.Task[None] | None = None
    active_readers: int = 0

    @property
    def process(self) -> asyncio.subprocess.Process:
        return self.handle.process

    @property
    def windows_job(self) -> Any:
        return self.handle.windows_job


@dataclass
class _CleanupState:
    """State held outside `ShellJobManager` with no back-reference to the manager or tasks.

    Keeping `ShellJobManager` and `asyncio.Task` objects out of `_CleanupState` ensures
    `weakref.finalize` never forms a strong reference cycle that prevents GC.
    """

    handles: dict[str, _KillHandle] = field(default_factory=dict)
    temp_dir: Path | None = None
    orphaned_logs: set[Path] = field(default_factory=set)


def _kill_handle(handle: _KillHandle) -> bool:
    """Stop a process tree at most once, returning False if OS termination failed."""
    if handle.tree_killed:
        return True
    try:
        _kill_tree(process=handle.process, job=handle.windows_job)
    except OSError:
        return False
    handle.tree_killed = True
    return True


def _kill_job_tree(job: _ShellJob) -> bool:
    return _kill_handle(job.handle)


def _cleanup_state_sync(state: _CleanupState) -> None:
    """Best-effort synchronous cleanup used by `close_sync()` and `weakref.finalize`."""
    for handle in list(state.handles.values()):
        _kill_handle(handle)
    state.handles.clear()
    for log_path in list(state.orphaned_logs):
        with contextlib.suppress(OSError):
            log_path.unlink(missing_ok=True)
            state.orphaned_logs.discard(log_path)
    temp_dir, state.temp_dir = state.temp_dir, None
    if temp_dir is not None:
        # On Windows, `TerminateJobObject` is asynchronous and children can hold log
        # handles open briefly; retry removal before giving up.
        for attempt in range(_RMTREE_RETRY_ATTEMPTS):
            try:
                shutil.rmtree(temp_dir)
                break
            except FileNotFoundError:
                break
            except OSError:
                if attempt + 1 < _RMTREE_RETRY_ATTEMPTS:
                    time.sleep(_RMTREE_RETRY_DELAY_SECONDS)
                else:
                    shutil.rmtree(temp_dir, ignore_errors=True)


class ShellJobManager:
    """Tracks background shell jobs for one harness engine and stops them on exit."""

    def __init__(
        self,
        *,
        max_concurrent: int = _MAX_CONCURRENT_JOBS,
        max_retained_finished: int = _MAX_RETAINED_FINISHED_JOBS,
        max_output_bytes: int = _MAX_OUTPUT_BYTES,
    ) -> None:
        self._max_concurrent = max_concurrent
        self._max_retained_finished = max_retained_finished
        self._max_output_bytes = max_output_bytes
        self._jobs: dict[str, _ShellJob] = {}
        self._state = _CleanupState()
        self._listeners: set[Callable[[], None]] = set()
        self._next_id = 1
        self._finish_seq = 0
        self._starting = 0
        self._closed = False
        # Fires at interpreter exit, and on GC once no monitor tasks remain active.
        self._finalizer = weakref.finalize(self, _cleanup_state_sync, self._state)

    @property
    def _temp_dir(self) -> Path | None:
        return self._state.temp_dir

    @property
    def closed(self) -> bool:
        return self._closed

    @property
    def running_count(self) -> int:
        return self._running_count()

    def job_counts(self) -> tuple[int, int]:
        """Return `(active_count, done_count)` without touching the filesystem.

        A job counts as active until its monitor sets `job.done`, matching the
        lifecycle boundary used by `clear_finished()` and `_prune_finished()`.
        """
        active = 0
        done = 0
        for job in self._jobs.values():
            if job.done.is_set():
                done += 1
            else:
                active += 1
        return active, done

    def add_listener(self, listener: Callable[[], None]) -> None:
        """Register a callback invoked when background jobs start, finish, or clear."""
        self._listeners.add(listener)

    def remove_listener(self, listener: Callable[[], None]) -> None:
        """Unregister a previously registered change callback."""
        self._listeners.discard(listener)

    def _notify_listeners(self) -> None:
        for listener in tuple(self._listeners):
            with contextlib.suppress(Exception):
                listener()

    def _running_count(self) -> int:
        return sum(1 for job in self._jobs.values() if not job.done.is_set())

    def _ensure_temp_dir(self) -> Path:
        if self._state.temp_dir is None:
            self._state.temp_dir = Path(tempfile.mkdtemp(prefix="consortium-shell-"))
        return self._state.temp_dir

    async def start(
        self, *, command: str, root: Path, shell: list[str]
    ) -> dict[str, Any]:
        if self._closed:
            raise ToolException(
                "Cannot start a background job: the harness is closing."
            )
        # Reserve a slot synchronously before the first `await` so parallel starts
        # cannot exceed `max_concurrent`.
        if self._running_count() + self._starting >= self._max_concurrent:
            raise ToolException(
                f"Cannot start more than {self._max_concurrent} running background "
                "shell jobs at once. Stop an existing job with manage_shell_job first."
            )
        self._starting += 1
        temp_dir: Path | None = None
        log_path: Path | None = None
        process: asyncio.subprocess.Process | None = None
        windows_job: Any = None
        try:
            job_id = f"job-{self._next_id}"
            self._next_id += 1
            temp_dir = self._ensure_temp_dir()
            log_path = temp_dir / f"{job_id}.log"

            # Open in append mode and close the parent's handle right after spawn so
            # reading the log later uses an independent file offset.
            with log_path.open("ab") as output_handle:
                process = await asyncio.create_subprocess_exec(
                    *shell,
                    _shell_text(command),
                    stdin=subprocess.DEVNULL,
                    stdout=output_handle,
                    stderr=subprocess.STDOUT,
                    cwd=root,
                    env=_environment(),
                    start_new_session=True,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            if os.name == "nt":
                try:
                    windows_job = WindowsJob(process.pid)
                except OSError:
                    # A very fast command may already have exited before assignment.
                    with contextlib.suppress(TimeoutError):
                        await asyncio.wait_for(process.wait(), timeout=0.05)
                    if process.returncode is None:
                        raise
            if self._closed:
                raise ToolException(
                    "Cannot start a background job: the harness is closing."
                )

            handle = _KillHandle(process=process, windows_job=windows_job)
            job = _ShellJob(
                job_id=job_id,
                command=command,
                handle=handle,
                log_path=log_path,
                started_at=_utc_now_iso(),
            )
            self._jobs[job_id] = job
            self._state.handles[job_id] = handle
            job.monitor_task = asyncio.create_task(self._monitor(job))
            self._notify_listeners()
            return self._summary(job)
        except BaseException:
            if process is not None:
                with contextlib.suppress(OSError):
                    _kill_tree(process=process, job=windows_job)
                current = asyncio.current_task()
                if current is None or not current.cancelling():
                    with contextlib.suppress(TimeoutError, OSError):
                        await asyncio.wait_for(process.wait(), timeout=1.0)
            if log_path is not None:
                with contextlib.suppress(OSError):
                    log_path.unlink(missing_ok=True)
            # If `close()` ran while we were spawning and could not remove `temp_dir`
            # because our log file was still open, remove the directory now.
            if self._closed and temp_dir is not None:
                current = asyncio.current_task()
                if current is None or not current.cancelling():
                    await _rmtree_with_retry_async(temp_dir)
                else:
                    shutil.rmtree(temp_dir, ignore_errors=True)
            raise
        finally:
            self._starting -= 1

    async def _monitor(self, job: _ShellJob) -> None:
        try:
            while True:
                try:
                    await asyncio.wait_for(job.process.wait(), timeout=_POLL_SECONDS)
                except TimeoutError:
                    if _file_size(job.log_path) > self._max_output_bytes:
                        if job.status == "running":
                            job.status = "stopped"
                            job.stop_reason = "Stopped: it wrote too much output."
                        _kill_job_tree(job)
                        await job.process.wait()
                        break
                else:
                    # Shell exited on its own; clean up any children and release the
                    # Windows Job handle.
                    _kill_job_tree(job)
                    if job.status == "running":
                        job.status = "exited"
                    break
        except asyncio.CancelledError:
            if job.status == "running":
                job.status = "stopped"
                job.stop_reason = "Stopped: monitor cancelled."
            _kill_job_tree(job)
            raise
        finally:
            if job.exit_code is None:
                job.exit_code = job.process.returncode
            if job.ended_at is None:
                job.ended_at = _utc_now_iso()
            if job.ended_order == 0:
                self._finish_seq += 1
                job.ended_order = self._finish_seq
            job.monitor_task = None
            job.done.set()
            self._prune_finished()
            self._notify_listeners()

    def list_jobs(self) -> list[dict[str, Any]]:
        return [self._summary(job) for job in self._jobs.values()]

    async def get_output(
        self,
        job_id: str,
        *,
        offset: int | None = None,
        wait_seconds: float = 0.0,
    ) -> dict[str, Any]:
        job = self._require_job(job_id)
        if offset is not None and offset < 0:
            raise ToolException("'offset' must be >= 0.")
        if not math.isfinite(wait_seconds) or not (
            0.0 <= wait_seconds <= _MAX_JOB_WAIT_SECONDS
        ):
            raise ToolException(
                f"'wait_seconds' must be between 0 and {int(_MAX_JOB_WAIT_SECONDS)}."
            )
        job.active_readers += 1
        try:
            if wait_seconds > 0 and not job.done.is_set():
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(job.done.wait(), timeout=wait_seconds)

            output_info = _read_log_file(
                job.log_path, offset=offset, is_running=not job.done.is_set()
            )
            return {**self._summary(job), **output_info}
        finally:
            job.active_readers -= 1
            if self._prune_finished() > 0:
                self._notify_listeners()

    async def stop(self, job_id: str) -> dict[str, Any]:
        job = self._require_job(job_id)
        job.active_readers += 1
        try:
            await self._terminate_job(job)
            output_info = _read_log_file(
                job.log_path, offset=None, is_running=not job.done.is_set()
            )
            return {**self._summary(job), **output_info}
        finally:
            job.active_readers -= 1
            self._prune_finished()
            self._notify_listeners()

    async def stop_all(self) -> list[dict[str, Any]]:
        """Stop all currently active background shell jobs without reading logs."""
        active_jobs = [job for job in self._jobs.values() if not job.done.is_set()]
        if not active_jobs:
            return []
        # Pin every snapshotted job synchronously before the first `await` so none
        # can be pruned or cleared while termination coroutines are scheduled.
        for job in active_jobs:
            job.active_readers += 1
        released: set[str] = set()

        async def _stop_one(job: _ShellJob) -> dict[str, Any]:
            try:
                await self._terminate_job(job)
                return self._summary(job)
            finally:
                if job.job_id not in released:
                    released.add(job.job_id)
                    job.active_readers -= 1

        try:
            results = await asyncio.gather(
                *(_stop_one(job) for job in active_jobs), return_exceptions=True
            )
        finally:
            # Release any jobs whose coroutine was cancelled before starting.
            for job in active_jobs:
                if job.job_id not in released:
                    released.add(job.job_id)
                    job.active_readers -= 1
            self._prune_finished()
            self._notify_listeners()

        summaries: list[dict[str, Any]] = []
        failed: list[str] = []
        for job, result in zip(active_jobs, results, strict=True):
            if isinstance(result, BaseException):
                if isinstance(result, asyncio.CancelledError):
                    raise result
                failed.append(f"{job.job_id}: {result}")
            else:
                summaries.append(result)
        if failed:
            stopped_part = (
                f"Stopped {', '.join(s['job_id'] for s in summaries)}; "
                if summaries
                else ""
            )
            raise ToolException(f"{stopped_part}failed to stop: {'; '.join(failed)}")
        return summaries

    async def _terminate_job(self, job: _ShellJob) -> None:
        if not job.done.is_set():
            prev_status = job.status
            prev_reason = job.stop_reason
            if job.status == "running":
                job.status = "stopped"
                job.stop_reason = "Stopped by request."
            killed = _kill_job_tree(job)
            wait_budget = _STOP_WAIT_SECONDS if killed else 0.0
            try:
                if wait_budget > 0:
                    await asyncio.wait_for(job.done.wait(), timeout=wait_budget)
            except TimeoutError:
                pass
            if not job.done.is_set():
                if job.process.returncode is None:
                    # Process is still alive; restore running state instead of
                    # falsely reporting successful termination.
                    job.status = prev_status
                    job.stop_reason = prev_reason
                    raise ToolException(
                        f"Failed to terminate background shell job {job.job_id!r} "
                        f"(pid {job.process.pid} is still running)."
                    )
                if job.monitor_task is not None and not job.monitor_task.done():
                    job.monitor_task.cancel()
                    current = asyncio.current_task()
                    try:
                        await job.monitor_task
                    except asyncio.CancelledError:
                        if current is not None and current.cancelling():
                            raise
                    except OSError:
                        pass
                job.done.set()

    def clear_finished(self) -> int:
        """Remove finished jobs without active readers and delete their logs."""
        self._retry_orphaned_logs()
        removable = [
            job
            for job in self._jobs.values()
            if job.status != "running" and job.done.is_set() and job.active_readers == 0
        ]
        for job in removable:
            self._jobs.pop(job.job_id, None)
            self._state.handles.pop(job.job_id, None)
            self._unlink_log(job.log_path)
        if removable:
            self._notify_listeners()
        return len(removable)

    async def close(self) -> None:
        """Stop every running background job, wait briefly for monitors, and remove logs."""
        self._closed = True
        monitors: list[asyncio.Task[None]] = []
        for job in list(self._jobs.values()):
            if job.status == "running":
                job.status = "stopped"
                job.stop_reason = "Stopped: harness closed."
            _kill_job_tree(job)
            if job.monitor_task is not None and not job.monitor_task.done():
                monitors.append(job.monitor_task)
        if monitors:
            _, pending = await asyncio.wait(monitors, timeout=_CLOSE_WAIT_SECONDS)
            for task in pending:
                task.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
        await self._cleanup_files_async()
        self._notify_listeners()

    def close_sync(self) -> None:
        """Synchronous best-effort teardown for interpreter exit."""
        self._closed = True
        for job in list(self._jobs.values()):
            if job.status == "running":
                job.status = "stopped"
                job.stop_reason = "Stopped: harness closed."
        self._jobs.clear()
        self._finalizer()

    async def _cleanup_files_async(self) -> None:
        self._jobs.clear()
        self._state.handles.clear()
        self._retry_orphaned_logs()
        temp_dir = self._state.temp_dir
        if temp_dir is not None:
            removed = await _rmtree_with_retry_async(temp_dir)
            if removed:
                self._state.temp_dir = None
                self._state.orphaned_logs.clear()
                self._finalizer.detach()
        else:
            self._finalizer.detach()

    def _unlink_log(self, log_path: Path) -> bool:
        try:
            log_path.unlink(missing_ok=True)
        except OSError:
            self._state.orphaned_logs.add(log_path)
            return False
        self._state.orphaned_logs.discard(log_path)
        return True

    def _retry_orphaned_logs(self) -> None:
        for log_path in list(self._state.orphaned_logs):
            try:
                log_path.unlink(missing_ok=True)
            except OSError:
                continue
            self._state.orphaned_logs.discard(log_path)

    def _require_job(self, job_id: str) -> _ShellJob:
        job = self._jobs.get(job_id)
        if job is None:
            known = ", ".join(self._jobs) or "none"
            raise ToolException(
                f"No background shell job with id {job_id!r}. Known jobs: {known}."
            )
        return job

    def _prune_finished(self) -> int:
        self._retry_orphaned_logs()
        finished = sorted(
            (
                job
                for job in self._jobs.values()
                if job.status != "running"
                and job.done.is_set()
                and job.active_readers == 0
            ),
            key=lambda job: job.ended_order,
        )
        excess = len(finished) - self._max_retained_finished
        to_remove = finished[: max(0, excess)]
        for old in to_remove:
            self._jobs.pop(old.job_id, None)
            self._state.handles.pop(old.job_id, None)
            self._unlink_log(old.log_path)
        return len(to_remove)

    @staticmethod
    def _summary(job: _ShellJob) -> dict[str, Any]:
        return {
            "job_id": job.job_id,
            "command": job.command,
            "pid": job.process.pid,
            "status": job.status,
            "exit_code": job.exit_code,
            "stop_reason": job.stop_reason,
            "started_at": job.started_at,
            "ended_at": job.ended_at,
            "output_bytes": _file_size(job.log_path),
        }


def build_shell_tool(
    root: Path, timeout_seconds: int, jobs: ShellJobManager | None = None
) -> BaseTool:
    """Return the `run_shell` tool, starting in the folder `root`."""
    return build_shell_tools(root=root, timeout_seconds=timeout_seconds, jobs=jobs)[0]


def build_shell_tools(
    root: Path, timeout_seconds: int, jobs: ShellJobManager | None = None
) -> list[BaseTool]:
    """Return `run_shell` and `manage_shell_job`, sharing a `ShellJobManager`."""
    shell_name, shell = _find_shell()
    manager = ShellJobManager() if jobs is None else jobs

    @risk(classify_command)
    @tool(
        description=(
            f"Run a {shell_name} command in the workspace ({root}). Each command gets "
            "a new shell, so a changed directory or variable does not carry over, and "
            "it cannot read input. By default (`background=False`), it waits up to "
            f"{timeout_seconds} seconds, returns the exit code and combined stdout/"
            "stderr, and stops any leftover child processes when it finishes. Set "
            "`background=True` for long-running binaries or servers: run the target "
            "program directly (do not detach with Start-Process or &); it returns a "
            "job_id immediately, streams output to a log capped at 20 MB, and stays "
            "running until stopped with manage_shell_job or when the harness exits. "
            "Prefer the file tools for reading, searching and changing files."
        )
    )
    async def run_shell(command: str, background: StrictBool = False) -> str:
        if background:
            summary = await manager.start(command=command, root=root, shell=shell)
            return json.dumps(summary, indent=2)

        # A file rather than a pipe: a pipe stays open for as long as any process the
        # command left behind, and has to be read while the command runs.
        with tempfile.TemporaryFile() as output:
            process = await asyncio.create_subprocess_exec(
                *shell,
                _shell_text(command),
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
                    try:
                        job = WindowsJob(process.pid)
                    except OSError:
                        with contextlib.suppress(TimeoutError):
                            await asyncio.wait_for(process.wait(), timeout=0.05)
                        if process.returncode is None:
                            raise
                stopped = await _wait(
                    process=process, output=output, timeout_seconds=timeout_seconds
                )
            finally:
                # Also when Ctrl-C cancels the call.
                _kill_tree(process=process, job=job)
            await process.wait()
            status = stopped or f"Exit code: {process.returncode}"
            return f"{status}\n{_read_output(output)}"

    @risk(classify_shell_job)
    @tool
    async def manage_shell_job(
        action: Annotated[
            ShellJobAction,
            Field(
                description=(
                    "'list' to list all tracked background jobs, 'output' to read "
                    "status and output of one job, or 'stop' to terminate a running "
                    "job and its child processes."
                )
            ),
        ],
        job_id: Annotated[
            str | None,
            Field(
                description=(
                    "Job id returned by run_shell(background=True). "
                    "Required for 'output' and 'stop'."
                )
            ),
        ] = None,
        offset: Annotated[
            int | None,
            Field(
                ge=0,
                description=(
                    "Optional byte offset into the job log for action='output' "
                    "(pass a previous next_offset to tail new output). Omit to read "
                    "a bounded snapshot of the full log."
                ),
            ),
        ] = None,
        wait_seconds: Annotated[
            float,
            Field(
                ge=0,
                le=_MAX_JOB_WAIT_SECONDS,
                description=(
                    "Optional seconds to wait for the job to exit before reading "
                    "output (for action='output', up to 30 seconds)."
                ),
            ),
        ] = 0.0,
    ) -> str:
        """List, read output from, or stop background shell jobs started by run_shell."""
        if action == "list":
            return json.dumps(manager.list_jobs(), indent=2)
        if not isinstance(job_id, str) or not job_id.strip():
            raise ToolException(f"'job_id' is required for action {action!r}.")
        if action == "output":
            result = await manager.get_output(
                job_id=job_id,
                offset=offset,
                wait_seconds=wait_seconds,
            )
            return json.dumps(result, indent=2)
        result = await manager.stop(job_id=job_id)
        return json.dumps(result, indent=2)

    return [run_shell, manage_shell_job]


# Windows PowerShell writes in the console's old code page otherwise.
_UTF8_OUTPUT = "[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false); "
# PowerShell exits with 1 for a program that failed with any other code.
_EXIT_CODE = (
    "if (-not $?) { if ($LASTEXITCODE) { exit $LASTEXITCODE } else { exit 1 } }"
)


def _shell_text(command: str) -> str:
    if os.name != "nt":
        return command
    # On a line of its own, which a comment at the end of the command cannot hide.
    return f"{_UTF8_OUTPUT}{command}\n{_EXIT_CODE}"


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _file_size(path: Path) -> int:
    try:
        return path.stat().st_size
    except OSError:
        return 0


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
def _kill_tree(process: asyncio.subprocess.Process, job: Any) -> None:
    if os.name == "nt":
        if job is not None:
            job.kill()
        elif process.returncode is None:
            # It could not be put in a job, just after it started.
            with contextlib.suppress(ProcessLookupError, OSError):
                process.kill()
        return
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    except PermissionError:
        # macOS reports EPERM when the process group is already gone; if the
        # process is still alive, surface the error so callers do not mark it stopped.
        if process.returncode is None:
            raise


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


def _trim_incomplete_utf8_tail(chunk: bytes) -> bytes:
    """Drop an incomplete trailing UTF-8 sequence when slicing mid-stream."""
    n = len(chunk)
    if n == 0:
        return chunk
    # Walk back over up to 3 trailing continuation bytes (`10xxxxxx`) to find the lead byte.
    i = n - 1
    while i >= max(0, n - 3) and (chunk[i] & 0xC0) == 0x80:
        i -= 1
    lead = chunk[i]
    if lead < 0x80:
        return chunk
    if (lead & 0xE0) == 0xC0:
        expected = 2
    elif (lead & 0xF0) == 0xE0:
        expected = 3
    elif (lead & 0xF8) == 0xF0:
        expected = 4
    else:
        return chunk
    if n - i < expected:
        return chunk[:i]
    return chunk


async def _rmtree_with_retry_async(temp_dir: Path) -> bool:
    """Remove `temp_dir`, retrying briefly on Windows while terminated children exit."""
    for attempt in range(_RMTREE_RETRY_ATTEMPTS):
        try:
            shutil.rmtree(temp_dir)
            return True
        except FileNotFoundError:
            return True
        except OSError:
            if attempt + 1 < _RMTREE_RETRY_ATTEMPTS:
                await asyncio.sleep(_RMTREE_RETRY_DELAY_SECONDS)
            else:
                shutil.rmtree(temp_dir, ignore_errors=True)
    return not temp_dir.exists()


def _read_log_file(
    path: Path, *, offset: int | None, is_running: bool = False
) -> dict[str, Any]:
    """Read a background job's log file without disturbing the child's write offset."""
    try:
        with path.open("rb") as output:
            size = output.seek(0, os.SEEK_END)
            if offset is None:
                output.seek(0)
                if size <= _MAX_OUTPUT_CHARS:
                    raw = output.read()
                    if is_running:
                        raw = _trim_incomplete_utf8_tail(raw)
                    text = raw.decode("utf-8", errors="replace")
                    next_offset = len(raw)
                    truncated = False
                else:
                    half = _MAX_OUTPUT_CHARS // 2
                    start = output.read(half).decode("utf-8", errors="replace")
                    output.seek(size - half)
                    end_raw = output.read(half)
                    trimmed_bytes = 0
                    if is_running:
                        trimmed_end = _trim_incomplete_utf8_tail(end_raw)
                        trimmed_bytes = len(end_raw) - len(trimmed_end)
                        end_raw = trimmed_end
                    end = end_raw.decode("utf-8", errors="replace")
                    text = f"{start}\n[{size - 2 * half} bytes cut]\n{end}"
                    next_offset = size - trimmed_bytes
                    truncated = True
                return {
                    "output": text,
                    "total_bytes": size,
                    "next_offset": next_offset,
                    "truncated": truncated,
                }

            actual_offset = min(offset, size)
            output.seek(actual_offset)
            chunk = output.read(_MAX_OUTPUT_CHARS)
            # Trim a trailing split codepoint if more bytes already exist or may still
            # arrive from a running job.
            if actual_offset + len(chunk) < size or is_running:
                trimmed = _trim_incomplete_utf8_tail(chunk)
                if trimmed or is_running:
                    chunk = trimmed
            next_offset = actual_offset + len(chunk)
            return {
                "output": chunk.decode("utf-8", errors="replace"),
                "offset": actual_offset,
                "total_bytes": size,
                "next_offset": next_offset,
                "has_more": next_offset < size,
            }
    except OSError as exc:
        raise ToolException(f"Cannot read background job output log: {exc}") from exc
