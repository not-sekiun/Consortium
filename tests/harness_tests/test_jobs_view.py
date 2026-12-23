import os
import sys

import pytest
from prompt_toolkit.formatted_text import fragment_list_to_text

from consortium.harness.tools.shell_tool import ShellJobManager, _find_shell
from consortium.harness.ui.jobs_view import handle_jobs_command
from consortium.harness.ui.terminal import ASCII_SYMBOLS

pytestmark = pytest.mark.anyio


# A finished job that printed characters which could redraw or split the screen.
@pytest.fixture
async def finished_job(tmp_path):
    script = tmp_path / "job.py"
    script.write_text(
        "print('one\\u2028two\\rthree\\x1b[31mred', flush=True)\n", encoding="utf-8"
    )
    prefix = "& " if os.name == "nt" else ""
    _, shell = _find_shell()
    jobs = ShellJobManager()
    try:
        job = await jobs.start(
            command=f'{prefix}"{sys.executable}" "{script}"', root=tmp_path, shell=shell
        )
        await jobs.get_output(job["job_id"], wait_seconds=10.0)
        yield jobs, job["job_id"]
    finally:
        await jobs.close()


# Runs a /jobs command, answering each question in turn. Returns what it showed, and
# its errors.
async def _run(
    jobs: ShellJobManager, arguments: str, *answers: str
) -> tuple[str, list[str]]:
    remaining = iter(answers)
    shown: list[str] = []
    errors: list[str] = []

    async def ask(
        message: str,
        default: str = "",
        is_password: bool = False,
        guard_typeahead: bool = False,
    ) -> str:
        return next(remaining)

    await handle_jobs_command(
        arguments,
        manager=jobs,
        symbols=ASCII_SYMBOLS,
        columns=lambda: 80,
        emit=lambda fragments: shown.append(fragment_list_to_text(fragments)),
        error=errors.append,
        ask=ask,
        notify_state_changed=lambda: None,
    )
    return "\n".join(shown), errors


async def test_a_command_with_extra_arguments_is_refused_and_changes_nothing(
    finished_job,
):
    jobs, job_id = finished_job
    _, errors = await _run(
        jobs, "manage", f"clear {job_id}", "refresh extra", "quit extra", "q"
    )

    assert len(errors) == 3
    assert [job["job_id"] for job in jobs.list_jobs()] == [job_id]


async def test_control_characters_in_a_jobs_output_are_shown_escaped(finished_job):
    jobs, job_id = finished_job
    shown, _ = await _run(jobs, f"output {job_id}")

    for escaped in ("\\u2028", "\\r", "\\x1b"):
        assert escaped in shown
    for raw in ("\u2028", "\r", "\x1b"):
        assert raw not in shown
