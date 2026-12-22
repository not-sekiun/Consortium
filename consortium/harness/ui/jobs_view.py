"""Formatting, completion, and management actions for the `/jobs` slash command.

Lets the operator list, inspect output from, stop, and clear background shell jobs
owned by the harness's `ShellJobManager`, both via direct subcommands (`/jobs`,
`/jobs output <id>`, `/jobs stop <id|all>`, `/jobs clear`) and interactively via
`/jobs manage`.
"""

from collections.abc import Callable, Iterator, Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

from langchain.tools import ToolException
from prompt_toolkit.completion import Completion
from prompt_toolkit.formatted_text import StyleAndTextTuples
from prompt_toolkit.utils import get_cwidth

from consortium.harness.tools.shell_tool import ShellJobManager
from consortium.harness.ui.arguments_view import escape_unprintable
from consortium.harness.ui.review_prompt import AskCallback
from consortium.harness.ui.terminal import Symbols

_MANAGE_QUESTION = "[o]utput <id>, [s]top <id|all>, [c]lear, [r]efresh or [q]uit? "
_MAX_COMMAND_PREVIEW = 60
_MIN_WRAP_WIDTH = 12

_SUBCOMMANDS: tuple[tuple[str, str], ...] = (
    ("list", "List all tracked background shell jobs."),
    ("output", "Show details and output for a job: /jobs output <job_id>."),
    ("stop", "Stop a running job or all jobs: /jobs stop <job_id|all>."),
    ("clear", "Remove finished jobs from the list."),
    ("manage", "Open an interactive prompt to inspect and stop jobs."),
)


def jobs_completions(
    manager: ShellJobManager | None, args_text: str
) -> Iterator[Completion]:
    """Yield tab-completions for `/jobs <subcommand> [target]`."""
    leading_space = bool(args_text) and args_text[-1].isspace()
    parts = args_text.split()

    if not parts or (len(parts) == 1 and not leading_space):
        prefix = parts[0] if parts else ""
        for name, description in _SUBCOMMANDS:
            if name.startswith(prefix):
                yield Completion(
                    name,
                    start_position=-len(prefix),
                    display_meta=description,
                )
        return

    subcommand = parts[0].lower()
    if subcommand not in ("output", "show", "log", "logs", "stop", "kill"):
        return
    if len(parts) > 2 or (len(parts) == 2 and leading_space):
        return
    if manager is None:
        return

    prefix = "" if leading_space else parts[1]
    jobs = manager.list_jobs()
    if subcommand in ("stop", "kill"):
        if "all".startswith(prefix) and any(j["status"] == "running" for j in jobs):
            yield Completion(
                "all",
                start_position=-len(prefix),
                display_meta="Stop all running jobs.",
            )
        candidates = [j for j in jobs if j["status"] == "running"]
    else:
        candidates = jobs

    for job in candidates:
        job_id = str(job["job_id"])
        if job_id.startswith(prefix):
            preview = _command_preview(str(job.get("command", "")), max_cells=40)
            yield Completion(
                job_id,
                start_position=-len(prefix),
                display_meta=f"({job['status']}) {preview}",
            )


def status_bar_jobs_fragment(
    manager: ShellJobManager | None,
) -> tuple[str, str] | None:
    """Return a compact status-bar fragment for tracked background jobs, or None.

    Uses `manager.job_counts()` so status-bar redraws perform zero filesystem I/O and
    stay consistent with `clear_finished()` completion state.
    """
    if manager is None:
        return None
    active, done = manager.job_counts()
    if active == 0 and done == 0:
        return None
    if active > 0:
        noun = "job" if active == 1 else "jobs"
        return ("class:status.jobs", f"{active} {noun} running")
    noun = "job" if done == 1 else "jobs"
    return ("class:status.hint", f"{done} {noun} done")


async def handle_jobs_command(
    arguments: str,
    *,
    manager: ShellJobManager,
    symbols: Symbols,
    columns: Callable[[], int] = lambda: 80,
    emit: Callable[[StyleAndTextTuples], None],
    error: Callable[[str], None],
    ask: AskCallback,
    notify_state_changed: Callable[[], None],
) -> None:
    """Dispatch `/jobs` subcommands."""
    tokens = arguments.split()
    if not tokens or tokens[0].lower() == "list":
        if len(tokens) > 1:
            error("Usage: /jobs [list | output <id> | stop <id|all> | clear | manage]")
            return
        _emit_jobs_list(
            manager.list_jobs(), symbols=symbols, columns=columns(), emit=emit
        )
        return

    subcommand = tokens[0].lower()
    rest = tokens[1:]

    if subcommand in ("output", "show", "log", "logs"):
        if len(rest) != 1:
            error("Which job? Use /jobs output <job_id>.")
            return
        await _show_job_output(
            rest[0],
            manager=manager,
            symbols=symbols,
            columns=columns(),
            emit=emit,
            error=error,
        )
        return

    if subcommand in ("stop", "kill"):
        if len(rest) != 1:
            error("Which job? Use /jobs stop <job_id> or /jobs stop all.")
            return
        await _stop_jobs(
            rest[0],
            manager=manager,
            symbols=symbols,
            emit=emit,
            error=error,
            notify_state_changed=notify_state_changed,
        )
        return

    if subcommand in ("clear", "prune"):
        if rest:
            error("Usage: /jobs clear")
            return
        _clear_finished(
            manager=manager,
            emit=emit,
            notify_state_changed=notify_state_changed,
        )
        return

    if subcommand == "manage":
        if rest:
            error("Usage: /jobs manage")
            return
        await _manage_interactive(
            manager=manager,
            symbols=symbols,
            columns=columns,
            emit=emit,
            error=error,
            ask=ask,
            notify_state_changed=notify_state_changed,
        )
        return

    error(
        f"Unknown /jobs action {tokens[0]!r}. "
        "Use /jobs [list | output <id> | stop <id|all> | clear | manage]."
    )


async def _manage_interactive(
    *,
    manager: ShellJobManager,
    symbols: Symbols,
    columns: Callable[[], int],
    emit: Callable[[StyleAndTextTuples], None],
    error: Callable[[str], None],
    ask: AskCallback,
    notify_state_changed: Callable[[], None],
) -> None:
    _emit_jobs_list(
        manager.list_jobs(),
        symbols=symbols,
        columns=columns(),
        emit=emit,
        show_hint=False,
    )
    while True:
        answer = (await ask(_MANAGE_QUESTION)).strip()
        if not answer:
            return
        parts = answer.split()
        verb = parts[0].lower()
        rest = parts[1:]
        if verb in ("q", "quit", "exit"):
            if rest:
                error(f"'{verb}' takes no arguments.")
                continue
            return
        if verb in ("r", "refresh", "l", "list"):
            if rest:
                error(f"'{verb}' takes no arguments.")
                continue
            _emit_jobs_list(
                manager.list_jobs(),
                symbols=symbols,
                columns=columns(),
                emit=emit,
                show_hint=False,
            )
            continue
        if verb in ("o", "output", "show", "log", "logs"):
            if len(rest) != 1:
                error("Use: output <job_id>")
                continue
            await _show_job_output(
                rest[0],
                manager=manager,
                symbols=symbols,
                columns=columns(),
                emit=emit,
                error=error,
            )
            continue
        if verb in ("s", "stop", "kill"):
            if len(rest) != 1:
                error("Use: stop <job_id> or stop all")
                continue
            await _stop_jobs(
                rest[0],
                manager=manager,
                symbols=symbols,
                emit=emit,
                error=error,
                notify_state_changed=notify_state_changed,
            )
            continue
        if verb in ("c", "clear", "prune"):
            if rest:
                error(f"'{verb}' takes no arguments (it clears all finished jobs).")
                continue
            _clear_finished(
                manager=manager,
                emit=emit,
                notify_state_changed=notify_state_changed,
            )
            continue
        error("Answer o <id>, s <id|all>, c, r or q.")


def _emit_jobs_list(
    jobs: Sequence[Mapping[str, Any]],
    *,
    symbols: Symbols,
    columns: int,
    emit: Callable[[StyleAndTextTuples], None],
    show_hint: bool = True,
) -> None:
    if not jobs:
        emit(
            [
                (
                    "class:hint",
                    "No background jobs. Commands started with "
                    "run_shell(background=True) appear here.",
                )
            ]
        )
        return

    id_width = max(get_cwidth(str(job["job_id"])) for job in jobs)
    status_entries = [_format_status(job) for job in jobs]
    status_width = max(get_cwidth(text) for _, text in status_entries)
    size_entries = [_format_bytes(int(job.get("output_bytes", 0))) for job in jobs]
    size_width = max(get_cwidth(text) for text in size_entries)

    for job, (status_style, status_text), size_text in zip(
        jobs, status_entries, size_entries, strict=True
    ):
        job_id = str(job["job_id"])
        pid = job.get("pid")
        pid_text = f"pid {pid}" if pid is not None else "pid ?"
        duration = _format_duration(job.get("started_at"), job.get("ended_at"))
        id_col = _pad_right(job_id, id_width + 2)
        status_col = _pad_right(status_text, status_width + 2)
        meta_col = f"{pid_text}  {duration}  {_pad_left(size_text, size_width)}  "
        prefix_cells = (
            get_cwidth(id_col) + get_cwidth(status_col) + get_cwidth(meta_col)
        )
        if prefix_cells + _MIN_WRAP_WIDTH > columns:
            header = _command_preview(
                f"{job_id} {status_text} {pid_text} {duration} {size_text}",
                max_cells=max(columns, _MIN_WRAP_WIDTH),
            )
            emit([("class:command", header)])
            _emit_wrapped_gutter_line(
                _command_preview(
                    str(job.get("command", "")),
                    max_cells=max(columns - 4, _MIN_WRAP_WIDTH),
                ),
                gutter=symbols.gutter,
                columns=columns,
                text_style="",
                emit=emit,
            )
        else:
            available = columns - prefix_cells
            command = _command_preview(
                str(job.get("command", "")),
                max_cells=min(_MAX_COMMAND_PREVIEW, available),
            )
            fragments: StyleAndTextTuples = [
                ("class:command", id_col),
                (status_style, status_col),
                ("class:hint", meta_col),
                ("", command),
            ]
            emit(fragments)
        stop_reason = job.get("stop_reason")
        if stop_reason:
            _emit_wrapped_gutter_line(
                escape_unprintable(str(stop_reason)),
                gutter=symbols.gutter,
                columns=columns,
                text_style="class:hint",
                emit=emit,
            )

    if show_hint:
        emit(
            [
                (
                    "class:hint",
                    "Use /jobs output <id>, /jobs stop <id|all>, /jobs clear, "
                    "or /jobs manage.",
                )
            ]
        )


async def _show_job_output(
    job_id: str,
    *,
    manager: ShellJobManager,
    symbols: Symbols,
    columns: int,
    emit: Callable[[StyleAndTextTuples], None],
    error: Callable[[str], None],
) -> None:
    try:
        result = await manager.get_output(job_id=job_id)
    except ToolException as exc:
        error(str(exc))
        return

    status_style, status_text = _format_status(result)
    size_text = _format_bytes(
        int(result.get("total_bytes", result.get("output_bytes", 0)))
    )
    pid = result.get("pid")
    duration = _format_duration(result.get("started_at"), result.get("ended_at"))
    emit(
        [
            ("class:command", str(result["job_id"])),
            ("", "  "),
            (status_style, status_text),
            ("class:hint", f"  pid {pid}  {duration}  {size_text}"),
        ]
    )
    emit(
        [
            ("class:argument", "  command  "),
            ("", escape_unprintable(str(result.get("command", "")))),
        ]
    )
    if result.get("stop_reason"):
        emit(
            [
                ("class:hint", f"  {escape_unprintable(str(result['stop_reason']))}"),
            ]
        )

    output = str(result.get("output", ""))
    if not output:
        emit([("class:hint", "  (no output yet)")])
        return

    # Split strictly on LF / CRLF so bare CR or Unicode line separators stay escaped
    # inline instead of fabricating fake line boundaries.
    lines = output.replace("\r\n", "\n").split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    for line in lines:
        _emit_wrapped_gutter_line(
            escape_unprintable(line),
            gutter=symbols.gutter,
            columns=columns,
            text_style="",
            emit=emit,
        )
    if result.get("truncated"):
        emit([("class:hint", "  (middle of output cut for display)")])


async def _stop_jobs(
    target: str,
    *,
    manager: ShellJobManager,
    symbols: Symbols,
    emit: Callable[[StyleAndTextTuples], None],
    error: Callable[[str], None],
    notify_state_changed: Callable[[], None],
) -> None:
    if target.lower() == "all":
        try:
            stopped = await manager.stop_all()
        except ToolException as exc:
            error(str(exc))
            return
        notify_state_changed()
        if not stopped:
            emit([("class:hint", "No running background jobs to stop.")])
            return
        ids = ", ".join(str(job["job_id"]) for job in stopped)
        noun = "job" if len(stopped) == 1 else "jobs"
        emit(
            [
                ("class:marker", f"{symbols.bullet} "),
                ("", f"Stopped {len(stopped)} background {noun}: {ids}."),
            ]
        )
        return

    try:
        result = await manager.stop(job_id=target)
    except ToolException as exc:
        error(str(exc))
        return
    notify_state_changed()
    status_style, status_text = _format_status(result)
    emit(
        [
            ("class:marker", f"{symbols.bullet} "),
            ("class:command", str(result["job_id"])),
            ("", " "),
            (status_style, status_text),
            ("class:hint", f" ({_format_bytes(int(result.get('output_bytes', 0)))})"),
        ]
    )


def _clear_finished(
    *,
    manager: ShellJobManager,
    emit: Callable[[StyleAndTextTuples], None],
    notify_state_changed: Callable[[], None],
) -> None:
    removed = manager.clear_finished()
    notify_state_changed()
    if removed == 0:
        emit([("class:hint", "No finished background jobs to clear.")])
        return
    noun = "job" if removed == 1 else "jobs"
    emit([("class:hint", f"Cleared {removed} finished background {noun}.")])


def _format_status(job: Mapping[str, Any]) -> tuple[str, str]:
    status = str(job.get("status", "unknown"))
    if status == "running":
        return ("class:status.jobs", "running")
    exit_code = job.get("exit_code")
    if status == "exited":
        if exit_code == 0:
            return ("class:status.ready", "exited (0)")
        suffix = f" ({exit_code})" if exit_code is not None else ""
        return ("class:error", f"exited{suffix}")
    if status == "stopped":
        return ("class:warning", "stopped")
    return ("class:hint", status)


def _format_bytes(size: int) -> str:
    if size < 1024:
        return f"{size} B"
    if size < 1024 * 1024:
        return f"{size / 1024:.1f} KB"
    return f"{size / (1024 * 1024):.1f} MB"


def _format_duration(started_at: Any, ended_at: Any) -> str:
    if not isinstance(started_at, str):
        return "?"
    try:
        start = datetime.fromisoformat(started_at)
        end = (
            datetime.fromisoformat(ended_at)
            if isinstance(ended_at, str)
            else datetime.now(UTC)
        )
    except ValueError:
        return "?"
    elapsed = max(0, int((end - start).total_seconds()))
    if elapsed < 60:
        return f"{elapsed}s"
    minutes, seconds = divmod(elapsed, 60)
    if minutes < 60:
        return f"{minutes}m{seconds:02d}s"
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h{minutes:02d}m"


def _pad_right(text: str, target_cells: int) -> str:
    return text + " " * max(0, target_cells - get_cwidth(text))


def _pad_left(text: str, target_cells: int) -> str:
    return " " * max(0, target_cells - get_cwidth(text)) + text


def _command_preview(command: str, max_cells: int = _MAX_COMMAND_PREVIEW) -> str:
    collapsed = " ".join(escape_unprintable(command).split())
    if get_cwidth(collapsed) <= max_cells:
        return collapsed
    budget = max(max_cells - 3, 1)
    out: list[str] = []
    used = 0
    for ch in collapsed:
        w = max(get_cwidth(ch), 0)
        if used + w > budget:
            break
        out.append(ch)
        used += w
    return "".join(out) + "..."


def _emit_wrapped_gutter_line(
    text: str,
    *,
    gutter: str,
    columns: int,
    text_style: str,
    emit: Callable[[StyleAndTextTuples], None],
) -> None:
    gutter_cells = 2 + get_cwidth(gutter) + 1
    width = max(columns - gutter_cells, _MIN_WRAP_WIDTH)
    parts = _wrap_cells(text, width)
    for index, part in enumerate(parts):
        prefix = f"  {gutter} " if index == 0 else f"  {' ' * get_cwidth(gutter)} "
        emit([("class:hint", prefix), (text_style, part)])


def _wrap_cells(text: str, width: int) -> list[str]:
    if not text:
        return [""]
    parts: list[str] = []
    current: list[str] = []
    used = 0
    for ch in text:
        w = max(get_cwidth(ch), 0)
        if current and used + w > width:
            parts.append("".join(current))
            current = [ch]
            used = w
        else:
            current.append(ch)
            used += w
    parts.append("".join(current))
    return parts
