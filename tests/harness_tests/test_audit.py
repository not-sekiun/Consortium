import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from langchain.messages import AIMessage, ToolMessage

from consortium.harness.config import CONSORTIUM_ROOT, load_config
from consortium.harness.engine import Engine
from consortium.harness.exceptions import ModelConfigError
from consortium.harness.permissions.audit import AuditLog
from consortium.harness.permissions.policy import (
    Classification,
    Mode,
    Permissions,
    Risk,
)
from consortium.harness.permissions.review import (
    Approve,
    Edit,
    Reject,
    ReviewDecision,
    ReviewItem,
)
from tests.harness_tests.fakes import (
    ScriptedModel,
    act,
    harness_config,
    tool_call,
    tool_calls,
)

_RISKY = Classification(Risk.RISKY, "It might change things.")


def _lines(directory: Path) -> list[dict[str, Any]]:
    return [
        json.loads(line)
        for path in sorted(directory.glob("audit-*.jsonl"))
        for line in path.read_text(encoding="utf-8").splitlines()
    ]


def _without_times(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {key: value for key, value in event.items() if key not in {"time", "session"}}
        for event in events
    ]


# The log on its own.


def test_each_event_is_one_json_line_in_a_file_per_day(tmp_path):
    days = iter(
        [
            datetime(2026, 12, 11, 9, tzinfo=UTC),  # checking the folder at startup
            datetime(2026, 12, 11, 23, 59, tzinfo=UTC),
            datetime(2026, 12, 12, 0, 1, tzinfo=UTC),
        ]
    )
    audit = AuditLog(tmp_path, session="s1", clock=lambda: next(days))
    for answer in ("approve", "reject"):
        audit.review(
            call_id="c1", tool="t", args={}, classification=_RISKY, answer=answer
        )

    first = (tmp_path / "audit-2026-12-11.jsonl").read_text(encoding="utf-8")
    second = (tmp_path / "audit-2026-12-12.jsonl").read_text(encoding="utf-8")
    assert json.loads(first) == {
        "time": "2026-12-11T23:59:00+00:00",
        "session": "s1",
        "event": "review",
        "call_id": "c1",
        "tool": "t",
        "args": {},
        "risk": "risky",
        "reason": "It might change things.",
        "answer": "approve",
    }
    assert json.loads(second)["answer"] == "reject"


def test_secrets_are_redacted_and_long_text_cut_short(tmp_path):
    audit = AuditLog(tmp_path)
    audit.review(
        call_id=None,
        tool="login",
        args={
            "user": "ada",
            "password": "hunter2",
            "headers": {"Authorization": "Bearer x", "author": "ada"},
            "API_KEY": "k",
            "items": [{"token": "t"}],
            "content": "x" * 2500,
        },
        classification=_RISKY,
        answer="approve",
    )

    (event,) = _lines(tmp_path)
    assert event["args"] == {
        "user": "ada",
        "password": "[redacted]",
        "headers": {"Authorization": "[redacted]", "author": "ada"},
        "API_KEY": "[redacted]",
        "items": [{"token": "[redacted]"}],
        "content": "x" * 2000 + "... (500 more characters)",
    }


@pytest.mark.parametrize(
    ("text", "logged"),
    [
        (
            'curl -H "Authorization: Bearer abc" https://x; ls',
            'curl -H "Authorization: [redacted]" https://x; ls',
        ),
        ("rm build\n# bearer x\nls", "rm build\n# bearer [redacted]\nls"),
        ('Accept: a\nCookie: s="abc"; t=1', "Accept: a\nCookie: [redacted]"),
        ('@{Authorization="Bearer abc"}', '@{Authorization="Bearer [redacted]"}'),
    ],
)
def test_only_the_secret_in_a_text_is_redacted(tmp_path, text, logged):
    audit = AuditLog(tmp_path)
    audit.review(
        call_id=None,
        tool="run_shell",
        args={"command": text},
        classification=_RISKY,
        answer="approve",
    )
    assert _lines(tmp_path)[0]["args"] == {"command": logged}


def test_text_that_utf_8_cannot_encode_is_logged(tmp_path):
    audit = AuditLog(tmp_path)
    assert audit.review(
        call_id=None,
        tool="run_shell",
        args={"command": "echo \ud83d"},
        classification=_RISKY,
        answer="approve",
    )
    assert _lines(tmp_path)[0]["args"] == {"command": "echo \ud83d"}


def test_without_a_folder_nothing_is_written(tmp_path):
    audit = AuditLog(None)
    audit.review(call_id=None, tool="t", args={}, classification=_RISKY, answer="x")
    assert not audit.enabled
    assert list(tmp_path.iterdir()) == []


def test_a_folder_that_cannot_be_written_stops_the_harness(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("", encoding="utf-8")
    with pytest.raises(ModelConfigError, match="Cannot write the permission audit log"):
        AuditLog(blocker / "logs")


# The log as the engine writes it.


class _Reviewer:
    def __init__(self, *decisions: ReviewDecision) -> None:
        self.decisions = list(decisions)

    async def __call__(self, item: ReviewItem) -> ReviewDecision:
        return self.decisions.pop(0)


def _engine(
    model: ScriptedModel,
    audit: Path,
    mode: Mode = Mode.ASK_RISKY,
    *,
    bypass: bool = False,
) -> Engine:
    config = harness_config(audit_log=str(audit))
    with (
        patch("consortium.harness.engine.load_config", return_value=config),
        patch("consortium.harness.engine.load_model", return_value=model),
    ):
        return Engine(
            config_path="config.yaml",
            permissions=Permissions(mode, bypass=bypass),
            tools=[act],
        )


def _ask(engine: Engine, *decisions: ReviewDecision) -> None:
    asyncio.run(engine.arun("Go.", _Reviewer(*decisions)))


# Calls in one model message run at the same time, so their lines can come in either
# order: this puts them in the order the model made the calls.
def _by_call(engine: Engine, events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    order = _call_ids(engine)
    return sorted(events, key=lambda event: order.index(event["call_id"]))


def _call_ids(engine: Engine) -> list[str]:
    return [
        call["id"]
        for message in engine.history
        for call in getattr(message, "tool_calls", [])
    ]


def test_calls_the_policy_allows_or_refuses_are_logged(tmp_path):
    engine = _engine(
        ScriptedModel.replying(
            tool_calls(
                ("act", {"command": "safe ls"}),
                ("act", {"command": "forbidden rm"}),
            ),
            "Done.",
        ),
        tmp_path,
    )
    _ask(engine)

    allowed, refused = _by_call(engine, _lines(tmp_path))
    assert [allowed["call_id"], refused["call_id"]] == _call_ids(engine)
    assert allowed["session"] == refused["session"] == engine.audit.session
    assert _without_times([allowed, refused]) == [
        {
            "event": "call",
            "call_id": allowed["call_id"],
            "tool": "act",
            "args": {"command": "safe ls"},
            "risk": "safe",
            "reason": allowed["reason"],
            "mode": "ask_risky",
            "bypass": False,
            "outcome": "allowed",
            "decided_by": "policy",
            "edited": False,
        },
        {
            "event": "call",
            "call_id": refused["call_id"],
            "tool": "act",
            "args": {"command": "forbidden rm"},
            "risk": "forbidden",
            "reason": refused["reason"],
            "mode": "ask_risky",
            "bypass": False,
            "outcome": "refused",
            "decided_by": "policy",
            "edited": False,
        },
    ]


def test_an_approved_call_is_logged_as_reviewed_then_run(tmp_path):
    engine = _engine(
        ScriptedModel.replying(tool_call("act", {"command": "risky make"}), "Done."),
        tmp_path,
    )
    _ask(engine, Approve())

    review, call = _lines(tmp_path)
    (call_id,) = _call_ids(engine)
    assert (review["event"], review["answer"], review["call_id"]) == (
        "review",
        "approve",
        call_id,
    )
    assert (call["event"], call["outcome"], call["decided_by"], call["call_id"]) == (
        "call",
        "allowed",
        "reviewer",
        call_id,
    )


def test_an_edit_is_logged_with_both_sets_of_arguments(tmp_path):
    engine = _engine(
        ScriptedModel.replying(tool_call("act", {"command": "risky make"}), "Done."),
        tmp_path,
    )
    _ask(engine, Edit({"command": "risky make test"}))

    review, call = _lines(tmp_path)
    assert review["answer"] == "edit"
    assert review["args"] == {"command": "risky make"}
    assert review["edited_args"] == {"command": "risky make test"}
    assert call["args"] == {"command": "risky make test"}
    assert (call["decided_by"], call["edited"]) == ("reviewer", True)


def test_an_edit_to_a_forbidden_call_is_logged_as_refused(tmp_path):
    engine = _engine(
        ScriptedModel.replying(tool_call("act", {"command": "risky make"}), "Done."),
        tmp_path,
    )
    _ask(engine, Edit({"command": "forbidden rm"}))

    _, call = _lines(tmp_path)
    assert (call["outcome"], call["decided_by"], call["edited"]) == (
        "refused",
        "policy",
        True,
    )


def test_a_rejected_call_is_only_logged_as_reviewed(tmp_path):
    engine = _engine(
        ScriptedModel.replying(tool_call("act", {"command": "risky make"}), "Done."),
        tmp_path,
    )
    _ask(engine, Reject("Not now."))

    (review,) = _lines(tmp_path)
    assert (review["answer"], review["message"]) == ("reject", "Not now.")


def test_without_the_ui_the_automatic_rejection_is_logged(tmp_path):
    engine = _engine(
        ScriptedModel.replying(tool_call("act", {"command": "risky make"}), "Done."),
        tmp_path,
    )
    engine.run("Build it.")

    (review,) = _lines(tmp_path)
    assert review["answer"] == "reject"
    assert "without its interactive UI" in review["message"]


def test_a_call_approved_for_the_session_is_logged_as_such_next_time(tmp_path):
    make = tool_call("act", {"command": "risky make"})
    engine = _engine(
        ScriptedModel.replying(
            make, "Done.", tool_call("act", {"command": "risky make"}), "Again."
        ),
        tmp_path,
    )
    _ask(engine, Approve(for_session=True))
    _ask(engine)

    first_review, first_run, second_run = _lines(tmp_path)
    assert first_review["answer"] == "approve_for_session"
    assert first_run["decided_by"] == "reviewer"
    assert second_run["decided_by"] == "session_approval"


def test_a_forbidden_call_the_bypass_flag_lets_through_is_logged(tmp_path):
    engine = _engine(
        ScriptedModel.replying(
            tool_calls(
                ("act", {"command": "safe ls"}),
                ("act", {"command": "forbidden rm"}),
            ),
            "Done.",
        ),
        tmp_path,
        bypass=True,
    )
    _ask(engine)

    safe, forbidden = _by_call(engine, _lines(tmp_path))
    assert (safe["decided_by"], safe["bypass"]) == ("policy", True)
    assert (forbidden["outcome"], forbidden["decided_by"]) == ("allowed", "bypass_flag")


def test_the_log_is_on_by_default_and_can_be_turned_off(tmp_path):
    config = tmp_path / "harness.yaml"
    config.write_text("llm: {provider: ollama, model: m}\n", encoding="utf-8")
    assert load_config(config).permissions.audit_log == str(
        CONSORTIUM_ROOT / "data" / "harness" / "logs"
    )
    config.write_text(
        "llm: {provider: ollama, model: m}\npermissions: {audit_log: null}\n",
        encoding="utf-8",
    )
    assert load_config(config).permissions.audit_log is None


def test_a_removed_folder_is_made_again(tmp_path):
    audit = tmp_path / "audit"
    engine = _engine(
        ScriptedModel.replying(tool_call("act", {"command": "safe ls"}), "Done."),
        audit,
    )
    for path in audit.iterdir():
        path.unlink()
    audit.rmdir()
    _ask(engine)

    assert [event["tool"] for event in _lines(audit)] == ["act"]


def test_a_call_that_cannot_be_logged_is_not_run(tmp_path):
    audit = tmp_path / "audit"
    engine = _engine(
        ScriptedModel.replying(tool_call("act", {"command": "safe ls"}), "Done."),
        audit,
    )
    for path in audit.iterdir():
        path.unlink()
    audit.rmdir()
    audit.write_text("", encoding="utf-8")  # a file where the folder was
    _ask(engine)

    (result,) = [m for m in engine.history if isinstance(m, ToolMessage)]
    assert result.status == "error"
    assert "could not write this call to its permission audit log" in result.text


def test_an_id_reused_by_a_later_response_is_replaced(tmp_path):
    reused = AIMessage(
        content="",
        tool_calls=[{"name": "act", "args": {"command": "safe ls"}, "id": "x"}],
    )
    engine = _engine(
        ScriptedModel.replying(
            AIMessage(
                content="",
                tool_calls=[
                    {"name": "act", "args": {"command": "risky make"}, "id": "x"}
                ],
            ),
            reused,
            "Done.",
        ),
        tmp_path,
    )
    _ask(engine, Approve())

    review, made, listed = _lines(tmp_path)
    assert review["call_id"] == made["call_id"] == "x"
    assert made["decided_by"] == "reviewer"
    assert listed["call_id"] != "x"
    assert (listed["decided_by"], listed["edited"]) == ("policy", False)
    assert listed["call_id"] in _call_ids(engine)


def test_a_call_to_an_unknown_tool_does_not_unpair_the_reviews(tmp_path):
    engine = _engine(
        ScriptedModel.replying(
            tool_calls(("no_such_tool", {}), ("act", {"command": "risky make"})),
            "Done.",
        ),
        tmp_path,
    )
    _ask(engine, Approve())

    _, make_id = _call_ids(engine)
    review = next(event for event in _lines(tmp_path) if event["event"] == "review")
    assert review["call_id"] == make_id
