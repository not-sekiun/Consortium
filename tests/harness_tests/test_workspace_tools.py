import asyncio
import gc
import json
import os
import subprocess
import sys
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from langchain.messages import AIMessage, ToolMessage
from langchain.tools import ToolException
from pydantic import ValidationError

from consortium.harness.config import PermissionRule
from consortium.harness.engine import Engine
from consortium.harness.permissions.policy import Mode, Permissions, Risk
from consortium.harness.permissions.review import Approve, ReviewItem
from consortium.harness.permissions.rules import compile_rules
from consortium.harness.permissions.tagging import tool_policy
from consortium.harness.tools import shell_tool
from consortium.harness.tools.shell_tool import ShellJobManager, build_shell_tools
from tests.harness_tests.fakes import ScriptedModel, tool_call, tool_calls


def _engine(
    folder: Path,
    *replies: str | AIMessage,
    mode: Mode = Mode.ALLOW_ALL,
    timeout_seconds: int = 60,
    max_tool_calls: int = 50,
    rules: Sequence[dict[str, Any]] = (),
) -> Engine:
    """An engine on a real config file, with its workspace in `folder`/ws."""
    config = folder / "harness.yaml"
    config.write_text(
        "llm: {provider: ollama, model: fake}\n"
        "permissions:\n"
        f"  audit_log: '{folder / 'ws' / 'logs'}'\n"
        f"  max_tool_calls_per_turn: {max_tool_calls}\n"
        f"  rules: {json.dumps(list(rules))}\n"
        "workspace:\n"
        f"  root: '{folder / 'ws'}'\n"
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


def test_a_path_rule_cannot_be_avoided_by_writing_the_path_another_way(
    tmp_path, workspace
):
    (workspace / "secrets").mkdir()
    (workspace / "secrets" / "plan.txt").write_text("needle", encoding="utf-8")
    engine = _engine(tmp_path, "Unused.")
    rule = PermissionRule.model_validate(
        {
            "tool": "read_file",
            "when": {"path": {"glob": "secrets/**"}},
            "risk": "forbidden",
        }
    )
    policy = tool_policy(engine.tools, compile_rules([rule], engine.tools))
    paths = [
        "secrets/plan.txt",
        "a/../secrets/plan.txt",
        str(workspace / "secrets" / "plan.txt"),
        f"../{workspace.name}/secrets/plan.txt",
    ]
    if os.name == "nt":
        # Relative to the current folder of the workspace's drive.
        paths.append(f"{workspace.drive}secrets/plan.txt")
    for path in paths:
        assert policy.classify("read_file", {"path": path}).risk is Risk.FORBIDDEN
    # The model hears which path to use.
    refusal = policy.classify("read_file", {"path": str(workspace / "a.txt")})
    assert refusal.risk is Risk.FORBIDDEN
    assert "'a.txt'" in refusal.reason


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
        ("docker run --rm alpine ls /", Risk.RISKY),
        ("Remove-Item -Recurse C:\\temp\\x", Risk.RISKY),
        ("rm -rf /", Risk.FORBIDDEN),
        ("echo a\0b", Risk.FORBIDDEN),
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
    assert "'src/a.py'" in linked.reason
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


def test_a_path_that_names_the_workspace_itself_is_answered_with_the_right_one(
    tmp_path, workspace
):
    write = {"path": "workspace/a.txt", "content": "x"}
    refused = _call(tmp_path, "write_file", **write)
    assert refused.status == "error"
    assert "'a.txt'" in refused.text
    assert not (workspace / "workspace").exists()

    # A folder that really has that name can be used.
    (workspace / "workspace").mkdir()
    assert _call(tmp_path, "write_file", **write).status == "success"
    assert (workspace / "workspace" / "a.txt").read_text(encoding="utf-8") == "x"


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


@pytest.mark.parametrize(
    ("old_text", "new_text", "expected"),
    [
        ("one\ntwo", "1\n2", b"1\n2\nthree\r\nfour\r\n"),
        ("\nthree\nfour", "\n3\n4", b"one\ntwo\n3\n4\r\n"),
        ("four", "4\n5", b"one\ntwo\nthree\r\n4\r\n5\r\n"),
        ("one", "0\n1", b"0\n1\ntwo\nthree\r\nfour\r\n"),
    ],
)
def test_a_file_with_both_line_endings_can_be_edited(
    tmp_path, workspace, old_text, new_text, expected
):
    (workspace / "a.txt").write_bytes(b"one\ntwo\nthree\r\nfour\r\n")
    _call(tmp_path, "edit_file", path="a.txt", old_text=old_text, new_text=new_text)
    assert (workspace / "a.txt").read_bytes() == expected


def test_text_that_utf_8_cannot_encode_is_refused(tmp_path, workspace):
    (workspace / "a.txt").write_bytes(b"one")
    result = _call(tmp_path, "write_file", path="a.txt", content="x\ud83d")
    assert result.status == "error"
    assert (workspace / "a.txt").read_bytes() == b"one"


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


def test_searching_follows_the_operators_rules_for_reading(tmp_path, workspace):
    for name in ("a.txt", "secrets/plan.txt", "drafts/b.txt", ".env"):
        (workspace / name).parent.mkdir(exist_ok=True)
        (workspace / name).write_text("needle", encoding="utf-8")
    rules = [
        {
            "tool": "read_file",
            "when": {"path": {"glob": glob}},
            "risk": level,
        }
        for glob, level in (
            ("secrets/**", "forbidden"),
            ("drafts/**", "risky"),
            (".env", "safe"),
        )
    ]
    engine = _engine(
        tmp_path,
        tool_calls(
            ("search_files", {"text": "needle"}),
            ("search_files", {"text": "needle", "directory": "secrets"}),
        ),
        "Done.",
        rules=rules,
    )
    asyncio.run(engine.arun("Go.", reviewer=_approve))

    everywhere, in_secrets = _results(engine)
    assert everywhere.text.splitlines() == [".env:1: needle", "a.txt:1: needle"]
    assert "plan.txt" not in in_secrets.text


def test_long_results_are_cut(tmp_path, workspace):
    (workspace / "a.txt").write_text("needle\n" * 5_000, encoding="utf-8")
    result = _call(tmp_path, "search_files", text="needle")
    assert len(result.text.splitlines()) < 300


# What the shell tool does, in the platform's real shell.


def _python(workspace: Path, code: str, name: str = "script.py") -> str:
    """A command that runs this code, in PowerShell or a POSIX shell."""
    script = workspace / name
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
        "sys.exit(5)\n",
    )
    text = _call(tmp_path, "run_shell", command=f"{command} # comment").text
    assert text.startswith("Exit code: 5\n")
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
    # Writes 30 MB, more than the limit, and then waits, as the size is only checked while
    # the command runs. Ends by itself after 30 seconds if it is not stopped.
    command = _python(
        workspace,
        "import time\n"
        "for _ in range(300): print('x' * 100_000, flush=True)\n"
        "time.sleep(30)\n",
    )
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


# Background shell jobs.


def test_background_shell_and_job_management_classification(tmp_path, workspace):
    engine = _engine(tmp_path, "Unused.")
    broad_safe = PermissionRule.model_validate({"tool": "*", "risk": "safe"})
    plain = tool_policy(engine.tools)
    under_safe = tool_policy(engine.tools, compile_rules([broad_safe], engine.tools))

    bg = plain.classify(
        "run_shell", {"command": "python server.py", "background": True}
    )
    assert bg.risk is Risk.RISKY
    assert "background" in bg.reason

    # Forbidden shell disasters stay forbidden even with background=True & safe rules.
    assert (
        under_safe.classify(
            "run_shell", {"command": "rm -rf /", "background": True}
        ).risk
        is Risk.FORBIDDEN
    )

    assert plain.classify("manage_shell_job", {"action": "list"}).risk is Risk.SAFE
    assert (
        plain.classify("manage_shell_job", {"action": "output", "job_id": "job-1"}).risk
        is Risk.SAFE
    )
    assert (
        plain.classify("manage_shell_job", {"action": "stop", "job_id": "job-1"}).risk
        is Risk.SAFE
    )

    for bad_args in (
        {"action": "kill", "job_id": "job-1"},
        {"action": "output"},
        {"action": "output", "job_id": "   "},
        {"action": "stop", "job_id": ""},
    ):
        assert under_safe.classify("manage_shell_job", bad_args).risk is Risk.FORBIDDEN


def test_background_job_lifecycle_tailing_and_stop_kills_children(tmp_path, workspace):
    # Starts a beating child, prints line1, waits for a trigger file, prints line2,
    # and then stays alive so `stop` must kill both parent and child.
    code = (
        _PARENT
        + "import os, sys, time\n"
        + "print('line1', flush=True)\n"
        + "while not os.path.exists('go'): time.sleep(0.05)\n"
        + "print('line2', flush=True)\n"
        + "time.sleep(60)\n"
    )
    command = _python(workspace, code)

    async def _run() -> None:
        jobs = ShellJobManager()
        run_shell, manage = build_shell_tools(
            root=workspace, timeout_seconds=30, jobs=jobs
        )
        try:
            start = time.monotonic()
            started = json.loads(
                await run_shell.ainvoke({"command": command, "background": True})
            )
            assert time.monotonic() - start < 5.0
            job_id = started["job_id"]
            assert started["status"] == "running"

            # Wait until both beat file and first line are flushed.
            for _ in range(100):
                out1 = json.loads(
                    await manage.ainvoke(
                        {"action": "output", "job_id": job_id, "offset": 0}
                    )
                )
                if "line1" in out1["output"] and (workspace / "beat").exists():
                    break
                await asyncio.sleep(0.05)
            assert "line1" in out1["output"]
            assert out1["status"] == "running"
            next_offset = out1["next_offset"]
            assert next_offset > 0

            # Trigger line2 and verify incremental tailing does not corrupt or repeat line1.
            (workspace / "go").write_text("1", encoding="utf-8")
            for _ in range(100):
                out2 = json.loads(
                    await manage.ainvoke(
                        {"action": "output", "job_id": job_id, "offset": next_offset}
                    )
                )
                if "line2" in out2["output"]:
                    break
                await asyncio.sleep(0.05)
            assert "line2" in out2["output"]
            assert "line1" not in out2["output"]

            # Full snapshot (no offset) still has both lines.
            full = json.loads(
                await manage.ainvoke({"action": "output", "job_id": job_id})
            )
            assert "line1" in full["output"]
            assert "line2" in full["output"]

            listed = json.loads(await manage.ainvoke({"action": "list"}))
            assert len(listed) == 1
            assert listed[0]["job_id"] == job_id
            assert listed[0]["status"] == "running"

            # Stopping terminates both the shell and its child process tree.
            stopped = json.loads(
                await manage.ainvoke({"action": "stop", "job_id": job_id})
            )
            assert stopped["status"] == "stopped"
            assert stopped["stop_reason"] == "Stopped by request."
            assert not _still_beating(workspace)

            # Stopping a second time is idempotent.
            stopped_again = json.loads(
                await manage.ainvoke({"action": "stop", "job_id": job_id})
            )
            assert stopped_again["status"] == "stopped"
        finally:
            await jobs.close()

    asyncio.run(_run())


def test_background_job_natural_exit_with_wait_seconds(tmp_path, workspace):
    command = _python(
        workspace, "import sys, time; time.sleep(0.2); print('all done'); sys.exit(1)"
    )

    async def _run() -> None:
        jobs = ShellJobManager()
        run_shell, manage = build_shell_tools(
            root=workspace, timeout_seconds=30, jobs=jobs
        )
        try:
            started = json.loads(
                await run_shell.ainvoke({"command": command, "background": True})
            )
            result = json.loads(
                await manage.ainvoke(
                    {
                        "action": "output",
                        "job_id": started["job_id"],
                        "wait_seconds": 10.0,
                    }
                )
            )
            assert result["status"] == "exited"
            assert result["exit_code"] == 1
            assert "all done" in result["output"]
        finally:
            await jobs.close()

    asyncio.run(_run())


def test_background_job_flooding_output_is_stopped_automatically(tmp_path, workspace):
    command = _python(
        workspace,
        "import time\n"
        "for _ in range(200):\n"
        "    print('x' * 10_000, flush=True)\n"
        "    time.sleep(0.01)\n",
    )

    async def _run() -> None:
        jobs = ShellJobManager(max_output_bytes=50_000)
        run_shell, manage = build_shell_tools(
            root=workspace, timeout_seconds=30, jobs=jobs
        )
        try:
            started = json.loads(
                await run_shell.ainvoke({"command": command, "background": True})
            )
            result = json.loads(
                await manage.ainvoke(
                    {
                        "action": "output",
                        "job_id": started["job_id"],
                        "wait_seconds": 10.0,
                    }
                )
            )
            assert result["status"] == "stopped"
            assert result["stop_reason"] == "Stopped: it wrote too much output."
        finally:
            await jobs.close()

    asyncio.run(_run())


def test_background_job_limits_unknown_id_and_pruning(tmp_path, workspace):
    sleeper = _python(workspace, "import time; time.sleep(60)", name="sleeper.py")
    quick = _python(workspace, "print('ok')", name="quick.py")

    async def _run() -> None:
        jobs = ShellJobManager(max_concurrent=1, max_retained_finished=1)
        run_shell, manage = build_shell_tools(
            root=workspace, timeout_seconds=30, jobs=jobs
        )
        try:
            # Unknown job_id raises ToolException.
            with pytest.raises(Exception, match="No background shell job"):
                await manage.ainvoke({"action": "output", "job_id": "job-999"})

            # Concurrent cap enforced.
            j1 = json.loads(
                await run_shell.ainvoke({"command": sleeper, "background": True})
            )
            with pytest.raises(Exception, match="Cannot start more than 1"):
                await run_shell.ainvoke({"command": sleeper, "background": True})
            await manage.ainvoke({"action": "stop", "job_id": j1["job_id"]})

            # Finished job pruning drops oldest beyond max_retained_finished.
            j2 = json.loads(
                await run_shell.ainvoke({"command": quick, "background": True})
            )
            await manage.ainvoke(
                {"action": "output", "job_id": j2["job_id"], "wait_seconds": 10.0}
            )
            listed = json.loads(await manage.ainvoke({"action": "list"}))
            assert [item["job_id"] for item in listed] == [j2["job_id"]]
        finally:
            await jobs.close()

    asyncio.run(_run())


def test_engine_close_stops_background_jobs_and_cleans_logs(tmp_path, workspace):
    command = _python(workspace, _WAITING_PARENT)

    async def _run() -> None:
        engine = _engine(
            tmp_path,
            tool_call("run_shell", {"command": command, "background": True}),
            "Started.",
        )
        await engine.arun("Start it.", reviewer=_approve)
        assert engine._shell_jobs is not None
        temp_dir = engine._shell_jobs._temp_dir
        assert temp_dir is not None and temp_dir.exists()

        # Wait for the beating child to prove it is running across turns.
        for _ in range(100):
            if (workspace / "beat").exists():
                break
            await asyncio.sleep(0.05)
        assert (workspace / "beat").exists()

        await engine.close()
        assert not _still_beating(workspace)
        assert not temp_dir.exists()

    asyncio.run(_run())


def test_cancelling_wait_for_output_does_not_kill_background_job(tmp_path, workspace):
    command = _python(workspace, _WAITING_PARENT)

    async def _run() -> None:
        jobs = ShellJobManager()
        run_shell, manage = build_shell_tools(
            root=workspace, timeout_seconds=30, jobs=jobs
        )
        try:
            started = json.loads(
                await run_shell.ainvoke({"command": command, "background": True})
            )
            for _ in range(100):
                if (workspace / "beat").exists():
                    break
                await asyncio.sleep(0.05)
            wait_call = asyncio.create_task(
                manage.ainvoke(
                    {
                        "action": "output",
                        "job_id": started["job_id"],
                        "wait_seconds": 30.0,
                    }
                )
            )
            await asyncio.sleep(0.1)
            wait_call.cancel()
            with pytest.raises(asyncio.CancelledError):
                await wait_call

            # Job is still alive after cancelling the output wait.
            status = json.loads(
                await manage.ainvoke({"action": "output", "job_id": started["job_id"]})
            )
            assert status["status"] == "running"
        finally:
            await jobs.close()
        assert not _still_beating(workspace)

    asyncio.run(_run())


def test_non_boolean_background_argument_is_forbidden_and_rejected(tmp_path, workspace):
    """Finding 3: `"true"` and `1` must not bypass rules matching `background: true`."""
    engine = _engine(tmp_path, "Unused.")
    forbid_bg = PermissionRule.model_validate(
        {
            "tool": "run_shell",
            "when": {"background": {"eq": True}},
            "risk": "forbidden",
        }
    )
    plain = tool_policy(engine.tools)
    with_rule = tool_policy(engine.tools, compile_rules([forbid_bg], engine.tools))

    assert (
        with_rule.classify("run_shell", {"command": "echo hi", "background": True}).risk
        is Risk.FORBIDDEN
    )
    for bad_bg in ("true", 1, 0, "false", None):
        assert (
            plain.classify(
                "run_shell", {"command": "echo hi", "background": bad_bg}
            ).risk
            is Risk.FORBIDDEN
        )
        assert (
            with_rule.classify(
                "run_shell", {"command": "echo hi", "background": bad_bg}
            ).risk
            is Risk.FORBIDDEN
        )

    # StrictBool also rejects `"true"` and `1` at the Pydantic validation boundary.
    run_shell, _ = build_shell_tools(root=workspace, timeout_seconds=5)
    for bad_bg in ("true", 1):
        with pytest.raises(ValidationError):
            asyncio.run(run_shell.ainvoke({"command": "echo hi", "background": bad_bg}))


def test_parallel_background_starts_enforce_concurrent_limit_and_close_race(
    tmp_path, workspace
):
    """Finding 4 & 7: simultaneous starts respect max_concurrent; close during spawn cleans up."""
    sleeper = _python(workspace, "import time; time.sleep(60)")

    async def _run() -> None:
        jobs = ShellJobManager(max_concurrent=1)
        run_shell, _ = build_shell_tools(root=workspace, timeout_seconds=30, jobs=jobs)
        try:
            results = await asyncio.gather(
                *(
                    run_shell.ainvoke({"command": sleeper, "background": True})
                    for _ in range(5)
                ),
                return_exceptions=True,
            )
            ok = [r for r in results if isinstance(r, str)]
            errs = [r for r in results if isinstance(r, Exception)]
            assert len(ok) == 1
            assert len(errs) == 4
            assert len(jobs.list_jobs()) == 1
        finally:
            await jobs.close()

        # Closing while a spawn is mid-flight kills the process and removes temp_dir.
        # Pause BEFORE the real spawn so no child process can escape WindowsJob
        # assignment during the artificial test pause.
        jobs2 = ShellJobManager(max_concurrent=2)
        run_shell2, _ = build_shell_tools(
            root=workspace, timeout_seconds=30, jobs=jobs2
        )
        spawn_started = asyncio.Event()
        release_spawn = asyncio.Event()
        orig_exec = asyncio.create_subprocess_exec

        async def _slow_exec(*args: Any, **kwargs: Any) -> Any:
            spawn_started.set()
            await release_spawn.wait()
            return await orig_exec(*args, **kwargs)

        with patch.object(asyncio, "create_subprocess_exec", side_effect=_slow_exec):
            start_task = asyncio.create_task(
                run_shell2.ainvoke({"command": sleeper, "background": True})
            )
            await asyncio.wait_for(spawn_started.wait(), timeout=5.0)
            temp_dir = jobs2._temp_dir
            assert temp_dir is not None
            await jobs2.close()
            release_spawn.set()
            with pytest.raises(Exception, match="harness is closing"):
                await start_task
            assert not temp_dir.exists()

        # Finding 4: a failure before spawn (e.g. mkdtemp OSError) must release its slot.
        jobs3 = ShellJobManager(max_concurrent=1)
        run_shell3, _ = build_shell_tools(
            root=workspace, timeout_seconds=30, jobs=jobs3
        )
        try:
            with patch(
                "consortium.harness.tools.shell_tool.tempfile.mkdtemp",
                side_effect=OSError("disk full"),
            ):
                with pytest.raises(OSError, match="disk full"):
                    await run_shell3.ainvoke({"command": sleeper, "background": True})
            # Slot was released: a subsequent start succeeds.
            started = json.loads(
                await run_shell3.ainvoke({"command": sleeper, "background": True})
            )
            assert started["status"] == "running"
        finally:
            await jobs3.close()

    asyncio.run(_run())


def test_close_does_not_re_kill_finished_jobs_and_isolates_kill_errors(
    tmp_path, workspace
):
    """Findings 2 & 5: finished jobs are never killed again; one kill error doesn't skip others."""
    quick = _python(workspace, "print('done')", name="quick.py")
    sleeper = _python(workspace, "import time; time.sleep(60)", name="sleeper.py")

    async def _run() -> None:
        jobs = ShellJobManager()
        run_shell, manage = build_shell_tools(
            root=workspace, timeout_seconds=30, jobs=jobs
        )
        try:
            j_done = json.loads(
                await run_shell.ainvoke({"command": quick, "background": True})
            )
            done_out = json.loads(
                await manage.ainvoke(
                    {
                        "action": "output",
                        "job_id": j_done["job_id"],
                        "wait_seconds": 10.0,
                    }
                )
            )
            assert done_out["status"] == "exited"
            j_run1 = json.loads(
                await run_shell.ainvoke({"command": sleeper, "background": True})
            )
            j_run2 = json.loads(
                await run_shell.ainvoke({"command": sleeper, "background": True})
            )

            killed_pids: list[int] = []
            orig_kill_tree = shell_tool._kill_tree

            def _tracking_kill(process: Any, job: Any) -> None:
                killed_pids.append(process.pid)
                if process.pid == j_run1["pid"]:
                    orig_kill_tree(process, job)
                    raise OSError("simulated kill failure")
                orig_kill_tree(process, job)

            temp_dir = jobs._temp_dir
            assert temp_dir is not None
            with patch.object(shell_tool, "_kill_tree", side_effect=_tracking_kill):
                await jobs.close()

            # Finished job's PID was NOT killed again; both running jobs were killed.
            assert j_done["pid"] not in killed_pids
            assert j_run1["pid"] in killed_pids
            assert j_run2["pid"] in killed_pids
            assert not temp_dir.exists()
        finally:
            await jobs.close()

    asyncio.run(_run())


def test_pruning_evicts_oldest_finished_not_oldest_started(tmp_path, workspace):
    """Finding 6: a long-running job started first that exits last must not be pruned first."""
    slow_code = (
        "import os, time\n"
        "while not os.path.exists('finish_slow'): time.sleep(0.05)\n"
        "print('slow-crash', flush=True)\n"
    )
    slow_script = workspace / "slow.py"
    slow_script.write_text(slow_code, encoding="utf-8")
    call = "& " if os.name == "nt" else ""
    slow_cmd = f'{call}"{sys.executable}" "{slow_script}"'
    fast_cmd = _python(workspace, "print('fast')")

    async def _run() -> None:
        jobs = ShellJobManager(max_concurrent=4, max_retained_finished=1)
        run_shell, manage = build_shell_tools(
            root=workspace, timeout_seconds=30, jobs=jobs
        )
        try:
            j_slow = json.loads(
                await run_shell.ainvoke({"command": slow_cmd, "background": True})
            )
            j_fast1 = json.loads(
                await run_shell.ainvoke({"command": fast_cmd, "background": True})
            )
            await manage.ainvoke(
                {"action": "output", "job_id": j_fast1["job_id"], "wait_seconds": 10.0}
            )
            j_fast2 = json.loads(
                await run_shell.ainvoke({"command": fast_cmd, "background": True})
            )
            await manage.ainvoke(
                {"action": "output", "job_id": j_fast2["job_id"], "wait_seconds": 10.0}
            )

            # Now let j_slow finish LAST: j_slow must be kept, j_fast2 pruned.
            (workspace / "finish_slow").write_text("go", encoding="utf-8")
            res = json.loads(
                await manage.ainvoke(
                    {
                        "action": "output",
                        "job_id": j_slow["job_id"],
                        "wait_seconds": 10.0,
                    }
                )
            )
            assert "slow-crash" in res["output"]
            listed_ids = [
                j["job_id"]
                for j in json.loads(await manage.ainvoke({"action": "list"}))
            ]
            assert listed_ids == [j_slow["job_id"]]
        finally:
            await jobs.close()

    asyncio.run(_run())


def test_tailing_multibyte_utf8_across_chunk_boundary_preserves_characters(
    tmp_path, workspace
):
    """Low finding: offset slicing must end on a UTF-8 character boundary."""
    log = workspace / "utf8.log"
    # 3-byte and 4-byte characters straddling a 10-byte chunk cap.
    original = "🔥é日本語🚀" * 10
    log.write_bytes(original.encode("utf-8"))

    chunks: list[str] = []
    offset = 0
    with patch.object(shell_tool, "_MAX_OUTPUT_CHARS", 10):
        while True:
            part = shell_tool._read_log_file(log, offset=offset)
            chunks.append(part["output"])
            assert "\ufffd" not in part["output"]
            offset = part["next_offset"]
            if not part["has_more"]:
                break
    assert "".join(chunks) == original

    # Live-end split UTF-8: a running job that has written only the first 2 bytes of
    # a 4-byte emoji must not emit U+FFFD or advance next_offset past the partial bytes.
    live_log = workspace / "live.log"
    emoji = "🔥".encode()
    live_log.write_bytes(b"hi" + emoji[:2])

    snap = shell_tool._read_log_file(live_log, offset=None, is_running=True)
    assert snap["output"] == "hi"
    assert snap["next_offset"] == 2

    part1 = shell_tool._read_log_file(live_log, offset=0, is_running=True)
    assert part1["output"] == "hi"
    assert part1["next_offset"] == 2

    # Once the remaining 2 bytes arrive, tailing from next_offset yields the full emoji.
    with live_log.open("ab") as fh:
        fh.write(emoji[2:])
    part2 = shell_tool._read_log_file(
        live_log, offset=part1["next_offset"], is_running=True
    )
    assert part2["output"] == "🔥"
    assert part2["next_offset"] == 6

    # Missing log file raises ToolException instead of returning empty output.
    with pytest.raises(Exception, match="Cannot read background job output log"):
        shell_tool._read_log_file(workspace / "missing.log", offset=0)


def test_close_sync_and_gc_finalizer_clean_up_jobs_and_logs(tmp_path, workspace):
    """Finding 7: close_sync() and GC finalizer both stop processes and remove logs."""
    command = _python(workspace, _WAITING_PARENT)

    async def _start_without_closing() -> Path:
        jobs = ShellJobManager()
        run_shell, _ = build_shell_tools(root=workspace, timeout_seconds=30, jobs=jobs)
        await run_shell.ainvoke({"command": command, "background": True})
        for _ in range(100):
            if (workspace / "beat").exists():
                break
            await asyncio.sleep(0.05)
        assert (workspace / "beat").exists()
        temp_dir = jobs._temp_dir
        assert temp_dir is not None
        jobs.close_sync()
        return temp_dir

    temp_dir = asyncio.run(_start_without_closing())
    assert not _still_beating(workspace)
    assert not temp_dir.exists()

    # Dropping a manager without calling close() triggers weakref.finalize on GC.
    (workspace / "beat").unlink()

    async def _drop_manager() -> Path:
        jobs = ShellJobManager()
        run_shell, _ = build_shell_tools(root=workspace, timeout_seconds=30, jobs=jobs)
        await run_shell.ainvoke({"command": command, "background": True})
        for _ in range(100):
            if (workspace / "beat").exists():
                break
            await asyncio.sleep(0.05)
        assert (workspace / "beat").exists()
        temp_dir2 = jobs._temp_dir
        assert temp_dir2 is not None
        return temp_dir2

    temp_dir2 = asyncio.run(_drop_manager())
    gc.collect()
    assert not _still_beating(workspace)
    assert not temp_dir2.exists()


@pytest.mark.skipif(os.name != "nt", reason="WindowsJob only runs on Windows")
def test_windows_job_kill_is_idempotent_and_kills_on_abrupt_parent_death(
    tmp_path, workspace
):
    """Finding 1 & WindowsJob idempotency: killing parent process abruptly kills job tree."""
    from consortium.harness.tools.windows_job import WindowsJob

    # 1. Double kill() is safe and idempotent.
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        wj = WindowsJob(proc.pid)
        wj.kill()
        wj.kill()
        proc.wait(timeout=5)
    finally:
        if proc.poll() is None:
            proc.kill()

    # 2. Abruptly terminating a parent Python process holding a WindowsJob stops
    #    its child via JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE without atexit running.
    driver = workspace / "driver.py"
    driver.write_text(
        "import subprocess, sys, time\n"
        "from consortium.harness.tools.windows_job import WindowsJob\n"
        "child_code = (\n"
        "    'import time\\n'\n"
        "    'for _ in range(600):\\n'\n"
        '    \'    open("beat", "a").write("x"); time.sleep(0.05)\'\n'
        ")\n"
        "p = subprocess.Popen([sys.executable, '-c', child_code])\n"
        "job = WindowsJob(p.pid)\n"
        "time.sleep(60)\n",
        encoding="utf-8",
    )
    repo_root = str(Path(__file__).resolve().parents[2])
    parent = subprocess.Popen(
        [sys.executable, str(driver)],
        cwd=workspace,
        env={**os.environ, "PYTHONPATH": repo_root},
    )
    try:
        deadline = time.monotonic() + 10.0
        while not (workspace / "beat").exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert (workspace / "beat").exists()
        # Abrupt kill (TerminateProcess on Windows): no atexit/finally runs.
        parent.kill()
        parent.wait(timeout=5)
        assert not _still_beating(workspace)
    finally:
        if parent.poll() is None:
            parent.kill()


def test_shell_job_manager_listeners_stop_all_and_clear_finished(tmp_path, workspace):
    """ShellJobManager notifies listeners on lifecycle events and supports stop_all/clear_finished."""
    long_cmd = _python(workspace, "import time; time.sleep(60)", name="long.py")
    fast_cmd = _python(workspace, "print('quick')", name="fast.py")

    async def _run() -> None:
        jobs = ShellJobManager()
        events = 0

        def on_change() -> None:
            nonlocal events
            events += 1

        def broken_listener() -> None:
            raise RuntimeError("listener error must be isolated")

        jobs.add_listener(on_change)
        jobs.add_listener(broken_listener)
        run_shell, manage = build_shell_tools(
            root=workspace, timeout_seconds=30, jobs=jobs
        )
        try:
            j1 = json.loads(
                await run_shell.ainvoke({"command": long_cmd, "background": True})
            )
            j2 = json.loads(
                await run_shell.ainvoke({"command": long_cmd, "background": True})
            )
            j3 = json.loads(
                await run_shell.ainvoke({"command": fast_cmd, "background": True})
            )
            await manage.ainvoke(
                {"action": "output", "job_id": j3["job_id"], "wait_seconds": 10.0}
            )
            assert jobs.running_count == 2
            assert events >= 4  # 3 starts + at least 1 exit

            # clear_finished removes only the finished job (j3), keeping j1 & j2 running.
            assert jobs.clear_finished() == 1
            assert {j["job_id"] for j in jobs.list_jobs()} == {
                j1["job_id"],
                j2["job_id"],
            }
            assert jobs.clear_finished() == 0

            # stop_all stops all running jobs.
            stopped = await jobs.stop_all()
            assert {j["job_id"] for j in stopped} == {j1["job_id"], j2["job_id"]}
            assert jobs.running_count == 0
            assert await jobs.stop_all() == []

            # Now clear_finished clears the 2 stopped jobs.
            assert jobs.clear_finished() == 2
            assert jobs.list_jobs() == []

            before_remove = events
            jobs.remove_listener(on_change)
            await jobs.close()
            assert events == before_remove
        finally:
            await jobs.close()

    asyncio.run(_run())


def test_shell_job_manager_stop_all_missing_log_prune_notify_and_orphan_retry(
    tmp_path, workspace, monkeypatch
):
    """M4, M6, M7, L1, L2 regressions for ShellJobManager."""
    long_cmd = _python(workspace, "import time; time.sleep(60)", name="long_m4.py")
    fast_cmd = _python(workspace, "print('ok')", name="fast_m7.py")

    async def _run() -> None:
        # 1. M7: get_output releasing last reader with max_retained_finished=0 notifies listeners.
        jobs0 = ShellJobManager(max_retained_finished=0)
        observed_counts: list[tuple[int, int]] = []
        jobs0.add_listener(lambda: observed_counts.append(jobs0.job_counts()))
        run_shell0, _ = build_shell_tools(
            root=workspace, timeout_seconds=30, jobs=jobs0
        )
        try:
            j = json.loads(
                await run_shell0.ainvoke({"command": fast_cmd, "background": True})
            )
            await jobs0.get_output(j["job_id"], wait_seconds=10.0)
            assert jobs0.list_jobs() == []
            assert observed_counts[-1] == (0, 0)
        finally:
            await jobs0.close()

        # 2. M4 + M6 + L2: stop_all succeeds even if log file is missing; job_counts does zero stat calls.
        jobs = ShellJobManager()
        run_shell, _ = build_shell_tools(root=workspace, timeout_seconds=30, jobs=jobs)
        try:
            j1 = json.loads(
                await run_shell.ainvoke({"command": long_cmd, "background": True})
            )
            internal_job = jobs._jobs[j1["job_id"]]
            # M6: even if status flips to "stopped" before done is set, job_counts stays active.
            internal_job.status = "stopped"
            assert jobs.job_counts() == (1, 0)
            internal_job.status = "running"

            # L2: job_counts never calls _file_size.
            stat_calls = 0
            orig_file_size = shell_tool._file_size

            def _counting_file_size(path: Path) -> int:
                nonlocal stat_calls
                stat_calls += 1
                return orig_file_size(path)

            monkeypatch.setattr(shell_tool, "_file_size", _counting_file_size)
            assert jobs.job_counts() == (1, 0)
            assert stat_calls == 0
            monkeypatch.setattr(shell_tool, "_file_size", orig_file_size)

            # M4: delete log file (or point to non-existent file) and call stop_all.
            internal_job.log_path = workspace / "nonexistent-log.log"
            stopped = await jobs.stop_all()
            assert [s["job_id"] for s in stopped] == [j1["job_id"]]
            assert jobs.job_counts() == (0, 1)

            # L1: failed unlink during clear_finished is tracked in orphaned_logs and retried.
            orphan = workspace / "orphan.log"
            orphan.write_text("data", encoding="utf-8")
            internal_job.log_path = orphan
            real_unlink = Path.unlink
            fail_once = True

            def _flaky_unlink(self: Path, missing_ok: bool = False) -> None:
                nonlocal fail_once
                if self == orphan and fail_once:
                    fail_once = False
                    raise PermissionError("locked")
                real_unlink(self, missing_ok=missing_ok)

            monkeypatch.setattr(Path, "unlink", _flaky_unlink)
            assert jobs.clear_finished() == 1
            assert orphan in jobs._state.orphaned_logs
            assert orphan.exists()
            # Subsequent clear_finished retries and removes the orphaned log.
            assert jobs.clear_finished() == 0
            assert orphan not in jobs._state.orphaned_logs
            assert not orphan.exists()
        finally:
            await jobs.close()

    asyncio.run(_run())


def test_shell_job_manager_stop_all_cancel_and_kill_failure_do_not_corrupt_state(
    tmp_path, workspace, monkeypatch
):
    """Round-2 regressions: cancelled stop_all releases readers; failed kill keeps live job running."""
    long_cmd = _python(workspace, "import time; time.sleep(60)", name="long_r2.py")

    async def _run() -> None:
        jobs = ShellJobManager()
        run_shell, _ = build_shell_tools(root=workspace, timeout_seconds=30, jobs=jobs)
        try:
            j1 = json.loads(
                await run_shell.ainvoke({"command": long_cmd, "background": True})
            )
            internal = jobs._jobs[j1["job_id"]]

            # 1. Cancelling stop_all immediately before gathered coroutines run must not leak active_readers.
            orig_gather = asyncio.gather

            def _cancel_before_start(*coros, **kwargs):
                for c in coros:
                    c.close()
                raise asyncio.CancelledError

            monkeypatch.setattr(asyncio, "gather", _cancel_before_start)
            with pytest.raises(asyncio.CancelledError):
                await jobs.stop_all()
            assert internal.active_readers == 0
            monkeypatch.setattr(asyncio, "gather", orig_gather)

            # 2. Failed OS termination keeps live job running and raises ToolException instead of faking done.
            orig_kill_tree = shell_tool._kill_tree

            def _failing_kill_tree(*, process, job):
                raise PermissionError("access denied")

            monkeypatch.setattr(shell_tool, "_kill_tree", _failing_kill_tree)
            with pytest.raises(ToolException, match="Failed to terminate"):
                await jobs.stop(j1["job_id"])
            assert internal.status == "running"
            assert not internal.done.is_set()
            assert not internal.handle.tree_killed
            assert jobs.job_counts() == (1, 0)

            with pytest.raises(ToolException, match="failed to stop"):
                await jobs.stop_all()
            assert internal.status == "running"
            assert not internal.done.is_set()

            # Restoring _kill_tree lets retry succeed cleanly.
            monkeypatch.setattr(shell_tool, "_kill_tree", orig_kill_tree)
            stopped = await jobs.stop_all()
            assert [s["job_id"] for s in stopped] == [j1["job_id"]]
            assert jobs.job_counts() == (0, 1)
            assert jobs.clear_finished() == 1

            # 3. POSIX PermissionError on a still-live process must propagate (not mark tree_killed).
            class _DummyProc:
                def __init__(self, returncode: int | None) -> None:
                    self.pid = 99999
                    self.returncode = returncode

            monkeypatch.setattr(shell_tool.os, "name", "posix")
            monkeypatch.setattr(
                shell_tool.os,
                "killpg",
                lambda pid, sig: (_ for _ in ()).throw(PermissionError("eperm")),
                raising=False,
            )
            monkeypatch.setattr(shell_tool.signal, "SIGKILL", 9, raising=False)
            live_handle = shell_tool._KillHandle(
                process=_DummyProc(None), windows_job=None
            )
            assert shell_tool._kill_handle(live_handle) is False
            assert live_handle.tree_killed is False
            dead_handle = shell_tool._KillHandle(
                process=_DummyProc(0), windows_job=None
            )
            assert shell_tool._kill_handle(dead_handle) is True
            assert dead_handle.tree_killed is True
        finally:
            await jobs.close()

    asyncio.run(_run())
