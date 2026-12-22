import asyncio
import os
import sys
import time
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from langchain.messages import AIMessage, ToolMessage

from consortium.harness.config import PermissionRule
from consortium.harness.engine import Engine
from consortium.harness.permissions.policy import Mode, Permissions, Risk
from consortium.harness.permissions.review import Approve, ReviewItem
from consortium.harness.permissions.rules import compile_rules
from consortium.harness.permissions.tagging import tool_policy
from tests.harness_tests.fakes import ScriptedModel, tool_call, tool_calls


def _engine(
    folder: Path,
    *replies: str | AIMessage,
    mode: Mode = Mode.ALLOW_ALL,
    timeout_seconds: int = 60,
    max_tool_calls: int = 50,
) -> Engine:
    """An engine on a real config file, with its workspace in `folder`/ws."""
    config = folder / "harness.yaml"
    config.write_text(
        "llm: {provider: ollama, model: fake}\n"
        "permissions:\n"
        "  audit_log: ws/logs\n"
        f"  max_tool_calls_per_turn: {max_tool_calls}\n"
        "workspace:\n"
        "  root: ws\n"
        f"  command_timeout_seconds: {timeout_seconds}\n",
        encoding="utf-8",
    )
    model = ScriptedModel.replying(*replies)
    with patch("consortium.harness.engine.load_model", return_value=model):
        return Engine(config_path=config, permissions=Permissions(mode))


async def _approve(item: ReviewItem) -> Approve:
    return Approve()


def _results(engine: Engine) -> list[ToolMessage]:
    return [m for m in engine.history if isinstance(m, ToolMessage)]


def _call(folder: Path, name: str, **args: Any) -> ToolMessage:
    """The result of one tool call made through the whole agent graph."""
    engine = _engine(folder, tool_call(name, args), "Done.")
    asyncio.run(engine.arun("Go.", reviewer=_approve))
    (result,) = _results(engine)
    return result


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    root = tmp_path / "ws"
    root.mkdir()
    return root


# How risky a call is.


@pytest.mark.parametrize(
    ("tool", "args", "expected"),
    [
        ("read_file", {"path": "notes.txt"}, Risk.SAFE),
        ("read_file", {"path": "sub/../notes.txt"}, Risk.SAFE),
        ("read_file", {"path": ".env"}, Risk.RISKY),
        ("read_file", {"path": "keys/Server.PEM"}, Risk.RISKY),
        ("read_file", {"path": "config/.env.production"}, Risk.RISKY),
        ("read_file", {"path": ".ssh/id_ed25519"}, Risk.RISKY),
        ("read_file", {"path": "../harness.yaml"}, Risk.FORBIDDEN),
        ("read_file", {"path": "logs/audit.jsonl"}, Risk.FORBIDDEN),
        ("list_files", {}, Risk.SAFE),
        ("list_files", {"directory": ".."}, Risk.FORBIDDEN),
        ("search_files", {"text": "x", "directory": "../ws-other"}, Risk.FORBIDDEN),
        ("write_file", {"path": "new.txt", "content": ""}, Risk.RISKY),
        ("write_file", {"path": "../new.txt", "content": ""}, Risk.FORBIDDEN),
        ("write_file", {"path": "logs/x", "content": ""}, Risk.FORBIDDEN),
        ("write_file", {"path": ".git/hooks/x", "content": ""}, Risk.FORBIDDEN),
        (
            "edit_file",
            {"path": "a/.GIT/config", "old_text": "a", "new_text": "b"},
            Risk.FORBIDDEN,
        ),
    ],
)
def test_file_calls_are_classified_by_their_path(
    tmp_path, workspace, tool, args, expected
):
    policy = tool_policy(_engine(tmp_path).tools)
    assert policy.classify(tool, args).risk is expected


def test_an_absolute_path_is_judged_by_where_it_leads(tmp_path, workspace):
    policy = tool_policy(_engine(tmp_path).tools)
    inside = {"path": str(workspace / "a.txt")}
    outside = {"path": str(tmp_path / "a.txt")}
    assert policy.classify("read_file", inside).risk is Risk.SAFE
    assert policy.classify("read_file", outside).risk is Risk.FORBIDDEN


@pytest.mark.skipif(os.name != "nt", reason="Windows file names")
@pytest.mark.parametrize("path", ["NUL", "a.txt:stream", ".env.", ".git./config"])
def test_windows_names_with_a_special_meaning_are_forbidden(tmp_path, workspace, path):
    policy = tool_policy(_engine(tmp_path).tools)
    args = {"path": path, "content": ""}
    assert policy.classify("write_file", args).risk is Risk.FORBIDDEN


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ("git status", Risk.RISKY),
        ("rm -rf ./build", Risk.RISKY),
        ("rm -rf ~/project/build", Risk.RISKY),
        ("Remove-Item -Recurse C:\\temp\\x", Risk.RISKY),
        ("rm -rf /", Risk.FORBIDDEN),
        ("sudo rm -rf --no-preserve-root /", Risk.FORBIDDEN),
        ("rm -rf ~", Risk.FORBIDDEN),
        ("rm -rf ~/*", Risk.FORBIDDEN),
        ("rm -rf $HOME/*", Risk.FORBIDDEN),
        ("cd x && sudo rm -rf /*", Risk.FORBIDDEN),
        ('rm -rf "$HOME"', Risk.FORBIDDEN),
        ("rm -rf ~/; echo done", Risk.FORBIDDEN),
        ("Remove-Item -Recurse -Force C:\\", Risk.FORBIDDEN),
        ("Remove-Item $env:USERPROFILE -Recurse", Risk.FORBIDDEN),
        ("rd /s /q D:\\", Risk.FORBIDDEN),
        ("dd if=/dev/zero of=/dev/sda", Risk.FORBIDDEN),
        ("mkfs.ext4 /dev/sda1", Risk.FORBIDDEN),
        ("format c:", Risk.FORBIDDEN),
        (":(){ :|:& };:", Risk.FORBIDDEN),
        (
            "python consortium.py harness --dangerously-skip-permissions",
            Risk.FORBIDDEN,
        ),
    ],
)
def test_shell_commands_are_never_safe_and_disasters_are_forbidden(
    tmp_path, command, expected
):
    policy = tool_policy(_engine(tmp_path).tools)
    assert policy.classify("run_shell", {"command": command}).risk is expected


def test_a_link_does_not_lead_out_of_the_workspace(tmp_path, workspace):
    (tmp_path / "secret.txt").write_text("needle", encoding="utf-8")
    try:
        (workspace / "link.txt").symlink_to(tmp_path / "secret.txt")
    except OSError:
        pytest.skip("creating links needs a privilege on this machine")

    assert _call(tmp_path, "read_file", path="link.txt").status == "error"
    assert "link.txt" not in _call(tmp_path, "list_files").text
    assert "needle" not in _call(tmp_path, "search_files", text="needle").text


def _link_folder(link: Path, target: Path) -> None:
    if os.name == "nt":
        # A junction, which needs no privilege.
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
    else:
        link.symlink_to(target, target_is_directory=True)


def test_folder_links_are_not_searched_even_when_they_loop(tmp_path, workspace):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("needle", encoding="utf-8")
    (workspace / "a.txt").write_text("needle", encoding="utf-8")
    _link_folder(workspace / "out", outside)
    _link_folder(workspace / "loop", workspace)

    found = _call(tmp_path, "search_files", text="needle").text
    assert found == "a.txt:1: needle"


def test_a_link_cannot_carry_a_permission_rule_to_another_folder(tmp_path, workspace):
    (workspace / "notes").mkdir()
    (workspace / "src").mkdir()
    _link_folder(workspace / "notes" / "link", workspace / "src")
    engine = _engine(tmp_path, "Unused.")
    rule = PermissionRule.model_validate(
        {"tool": "*", "when": {"path": {"glob": "notes/**"}}, "risk": "safe"}
    )
    policy = tool_policy(engine.tools, compile_rules([rule], engine.tools))

    direct = policy.classify("write_file", {"path": "notes/a.py", "content": ""})
    linked = policy.classify("write_file", {"path": "notes/link/a.py", "content": ""})
    assert direct.risk is Risk.SAFE
    assert linked.risk is Risk.FORBIDDEN
    assert str(workspace / "src" / "a.py") in linked.reason
    # An argument the tool does not have cannot make the rule match.
    shell = policy.classify("run_shell", {"command": "ls", "path": "notes/a"})
    assert shell.risk is Risk.RISKY


def test_hard_links_do_not_reach_the_harnesss_own_files(tmp_path, workspace):
    engine = _engine(tmp_path, "Unused.")
    policy = tool_policy(engine.tools)
    log = workspace / "logs" / "audit-old.jsonl"
    log.write_text("{}", encoding="utf-8")
    other = tmp_path / "other.txt"
    other.write_text("x", encoding="utf-8")
    os.link(tmp_path / "harness.yaml", workspace / "config.txt")
    os.link(log, workspace / "log.txt")
    os.link(other, workspace / "other.txt")

    def risk(tool: str, path: str) -> Risk:
        return policy.classify(tool, {"path": path}).risk

    assert risk("read_file", "config.txt") is Risk.FORBIDDEN
    assert risk("read_file", "log.txt") is Risk.FORBIDDEN
    assert risk("read_file", "other.txt") is Risk.SAFE
    assert risk("write_file", "other.txt") is Risk.FORBIDDEN


@pytest.mark.skipif(os.name != "nt", reason="only Windows has network paths")
@pytest.mark.parametrize("path", [r"\\host\share\x", "//host/share/x", r"\\?\C:\x"])
def test_a_network_path_is_refused_without_looking_it_up(
    tmp_path, workspace, monkeypatch, path
):
    policy = tool_policy(_engine(tmp_path, "Unused.").tools)

    # The file system is the boundary here: a real lookup would contact the host.
    def lookup(*args: Any, **kwargs: Any) -> Path:
        raise AssertionError("looked up")

    monkeypatch.setattr(Path, "resolve", lookup)
    for tool, args in (
        ("read_file", {"path": path}),
        ("write_file", {"path": path, "content": ""}),
        ("list_files", {"directory": path}),
    ):
        assert policy.classify(tool, args).risk is Risk.FORBIDDEN


def test_a_call_that_became_riskier_after_it_was_let_through_is_refused(
    tmp_path, workspace
):
    # The read is let through when the model asks, but not by the time the write next to
    # it has been reviewed.
    (workspace / "a.txt").write_text("needle", encoding="utf-8")
    engine = _engine(
        tmp_path,
        tool_calls(
            ("write_file", {"path": "b.txt", "content": ""}),
            ("read_file", {"path": "a.txt"}),
        ),
        "Done.",
        mode=Mode.ASK_RISKY,
    )
    permissions = engine.permissions

    async def reviewer(item: ReviewItem) -> Approve:
        permissions.mode = Mode.ASK_ALL
        return Approve()

    asyncio.run(engine.arun("Go.", reviewer=reviewer))
    write, read = _results(engine)
    assert write.status == "success"
    assert read.status == "error"
    assert "needs approval now" in read.text


# What the file tools do.


def test_a_forbidden_write_changes_nothing(tmp_path, workspace):
    result = _call(tmp_path, "write_file", path="../out.txt", content="x")
    assert result.status == "error"
    assert not (tmp_path / "out.txt").exists()


def test_writing_creates_folders_and_keeps_the_text_as_given(tmp_path, workspace):
    result = _call(tmp_path, "write_file", path="a/b.txt", content="one\ntwo é\n")
    assert result.status == "success"
    assert (workspace / "a" / "b.txt").read_bytes() == "one\ntwo é\n".encode()


def test_editing_keeps_the_files_line_endings(tmp_path, workspace):
    (workspace / "a.txt").write_bytes(b"one\r\ntwo\r\nthree\r\n")
    _call(tmp_path, "edit_file", path="a.txt", old_text="one\ntwo", new_text="1\n2")
    assert (workspace / "a.txt").read_bytes() == b"1\r\n2\r\nthree\r\n"


@pytest.mark.parametrize("old_text", ["missing", "same", ""])
def test_an_edit_that_is_not_unique_changes_nothing(tmp_path, workspace, old_text):
    (workspace / "a.txt").write_bytes(b"same same")
    result = _call(tmp_path, "edit_file", path="a.txt", old_text=old_text, new_text="x")
    assert result.status == "error"
    assert (workspace / "a.txt").read_bytes() == b"same same"


def test_an_edit_whose_matches_overlap_is_not_unique(tmp_path, workspace):
    (workspace / "a.txt").write_text("aaa", encoding="utf-8")
    result = _call(tmp_path, "edit_file", path="a.txt", old_text="aa", new_text="b")
    assert result.status == "error"
    assert (workspace / "a.txt").read_text(encoding="utf-8") == "aaa"


@pytest.mark.skipif(os.name == "nt", reason="Windows has no named pipes in folders")
def test_writing_to_a_pipe_is_an_error_instead_of_blocking(tmp_path, workspace):
    os.mkfifo(workspace / "pipe")
    result = _call(tmp_path, "write_file", path="pipe", content="x")
    assert result.status == "error"


def test_edits_made_in_parallel_are_all_kept(tmp_path, workspace):
    (workspace / "a.txt").write_bytes(b"<0><1><2><3>")
    edits = [
        ("edit_file", {"path": "a.txt", "old_text": f"<{n}>", "new_text": f"[{n}]"})
        for n in range(4)
    ]
    engine = _engine(tmp_path, tool_calls(*edits), "Done.")
    asyncio.run(engine.arun("Go.", reviewer=_approve))
    assert (workspace / "a.txt").read_bytes() == b"[0][1][2][3]"


def test_reading_part_of_a_file_says_which_part(tmp_path, workspace):
    (workspace / "a.txt").write_bytes(b"1\r\n2\r\n3\r\n4\r\n")
    assert _call(tmp_path, "read_file", path="a.txt").text == "1\n2\n3\n4"
    part = _call(tmp_path, "read_file", path="a.txt", offset=2, limit=2).text
    assert part.startswith("2\n3\n")
    assert "2-3 of 4" in part


@pytest.mark.parametrize("line", ["x" * 99 + "\n", "x" * 1_000_000])
def test_reading_a_huge_file_returns_a_bounded_part(tmp_path, workspace, line):
    (workspace / "a.txt").write_text(line * (1_000_000 // len(line)), encoding="utf-8")
    result = _call(tmp_path, "read_file", path="a.txt", limit=1_000_000)
    assert len(result.text) < 20_000


@pytest.mark.parametrize("path", ["missing.txt", "folder", "binary", "latin1"])
def test_a_file_that_cannot_be_read_is_an_error_the_model_sees(
    tmp_path, workspace, path
):
    (workspace / "folder").mkdir()
    (workspace / "binary").write_bytes(b"a\0b")
    (workspace / "latin1").write_bytes(b"\xe9")
    assert _call(tmp_path, "read_file", path=path).status == "error"


def test_listing_matches_patterns_and_leaves_out_the_harnesss_own_files(
    tmp_path, workspace
):
    for name in ("a.py", "src/b.py", "src/c.txt", ".venv/d.py", "logs/e.py"):
        path = workspace / name
        path.parent.mkdir(exist_ok=True)
        path.touch()
    top = _call(tmp_path, "list_files").text.splitlines()
    assert top == [".venv/", "a.py", "src/"]
    found = _call(tmp_path, "list_files", pattern="**/*.py").text.splitlines()
    assert found == ["a.py", "src/b.py"]


def test_searching_skips_files_that_may_hold_secrets(tmp_path, workspace):
    (workspace / "a.txt").write_text("one\nA Needle (here\n", encoding="utf-8")
    (workspace / ".env").write_text("needle (here", encoding="utf-8")
    result = _call(tmp_path, "search_files", text="needle (here")
    assert result.text == "a.txt:2: A Needle (here"


def test_long_results_are_cut(tmp_path, workspace):
    (workspace / "a.txt").write_text("needle\n" * 5_000, encoding="utf-8")
    result = _call(tmp_path, "search_files", text="needle")
    assert len(result.text.splitlines()) < 300


# What the shell tool does, in the platform's real shell.


def _python(workspace: Path, code: str) -> str:
    """A command that runs this code, in PowerShell or a POSIX shell."""
    script = workspace / "script.py"
    script.write_text(code, encoding="utf-8")
    call = "& " if os.name == "nt" else ""
    return f'{call}"{sys.executable}" "{script}"'


def test_a_command_returns_its_output_and_exit_code(tmp_path, workspace):
    command = _python(
        workspace,
        "import os, sys\n"
        "print(os.getcwd())\n"
        "sys.stderr.write('oops\\n')\n"
        "sys.stdout.buffer.write('é'.encode())\n"
        "sys.exit(1)\n",
    )
    text = _call(tmp_path, "run_shell", command=command).text
    assert text.startswith("Exit code: 1\n")
    assert str(workspace.resolve()) in text
    assert "oops" in text
    assert "é" in text


def test_a_command_does_not_get_secrets_or_input(tmp_path, workspace, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-secret")
    monkeypatch.setenv("HARMLESS", "kept")
    command = _python(
        workspace,
        "import os, sys\n"
        "print(os.environ.get('OPENAI_API_KEY'), os.environ.get('HARMLESS'))\n"
        "print(repr(sys.stdin.read()))\n",
    )
    text = _call(tmp_path, "run_shell", command=command).text
    assert "sk-secret" not in text
    assert "kept" in text
    assert text.rstrip().endswith("''")


def test_the_middle_of_long_output_is_cut(tmp_path, workspace):
    command = _python(workspace, "print('first'); print('x' * 10**6); print('last')")
    text = _call(tmp_path, "run_shell", command=command).text
    assert len(text) < 20_000
    assert "first" in text
    assert "last" in text


def test_a_command_that_floods_its_output_is_stopped(tmp_path, workspace):
    # Ends by itself at 200 MB, so it cannot fill the disk if it is not stopped.
    command = _python(workspace, "for _ in range(2_000): print('x' * 100_000)")
    text = _call(tmp_path, "run_shell", command=command).text
    assert text.startswith("Stopped: it wrote too much output.")


# Starts a child that keeps writing to a file, and waits for it. The child ends by
# itself after about 30 seconds, so none is left running if it is not stopped.
_PARENT = (
    "import subprocess, sys\n"
    "code = 'import time\\nfor _ in range(600):\\n"
    '    open("beat", "a").write("x"); time.sleep(0.05)\'\n'
    "subprocess.Popen([sys.executable, '-c', code])\n"
)
_WAITING_PARENT = _PARENT + "import time; time.sleep(60)\n"


def _still_beating(workspace: Path) -> bool:
    beat = workspace / "beat"
    # A write under way when the process was killed may still land.
    time.sleep(0.3)
    before = beat.stat().st_size
    time.sleep(0.5)
    return beat.stat().st_size > before


def test_a_command_that_runs_too_long_is_stopped_with_its_children(tmp_path, workspace):
    command = _python(workspace, _WAITING_PARENT)
    engine = _engine(
        tmp_path,
        tool_call("run_shell", {"command": command}),
        "Done.",
        timeout_seconds=5,
    )
    asyncio.run(engine.arun("Go.", reviewer=_approve))
    assert _results(engine)[0].text.startswith("Stopped: it was still running")
    assert not _still_beating(workspace)


def test_cancelling_the_turn_stops_the_command_with_its_children(tmp_path, workspace):
    command = _python(workspace, _WAITING_PARENT)
    engine = _engine(tmp_path, tool_call("run_shell", {"command": command}))

    async def cancel_once_running() -> None:
        turn = asyncio.create_task(engine.arun("Go.", reviewer=_approve))
        async with asyncio.timeout(30):
            while not (workspace / "beat").exists():
                await asyncio.sleep(0.05)
        turn.cancel()
        with pytest.raises(asyncio.CancelledError):
            await turn

    asyncio.run(cancel_once_running())
    assert not _still_beating(workspace)


def test_background_processes_end_with_the_command(tmp_path, workspace):
    code = (
        _PARENT + "import time, os\nwhile not os.path.exists('beat'): time.sleep(0.05)"
    )
    text = _call(tmp_path, "run_shell", command=_python(workspace, code)).text
    assert text.startswith("Exit code: 0")
    assert not _still_beating(workspace)


# The limit on tool calls.


def test_a_looping_model_is_stopped_even_when_every_call_is_reviewed(
    tmp_path, workspace
):
    writes = [
        tool_call("write_file", {"path": f"{n}.txt", "content": ""}) for n in range(4)
    ]
    engine = _engine(tmp_path, *writes, "Again.", mode=Mode.ASK_RISKY, max_tool_calls=3)
    reviewed: list[ReviewItem] = []

    async def approve(item: ReviewItem) -> Approve:
        reviewed.append(item)
        return Approve()

    asyncio.run(engine.arun("Go.", reviewer=approve))
    # The call over the limit is neither reviewed nor run.
    assert len(reviewed) == 3
    assert sorted(p.name for p in workspace.glob("*.txt")) == [
        "0.txt",
        "1.txt",
        "2.txt",
    ]
    assert _results(engine)[-1].status == "error"
    # The next turn starts counting again, on a valid conversation.
    assert asyncio.run(engine.arun("Go on.", reviewer=approve)) == "Again."
