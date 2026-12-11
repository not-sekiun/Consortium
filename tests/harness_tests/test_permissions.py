import asyncio
from collections.abc import Mapping
from typing import Any
from unittest.mock import patch

import pytest
from langchain.messages import AIMessage, ToolMessage
from langchain.tools import tool

from consortium.harness.engine import Engine
from consortium.harness.permissions.policy import (
    Classification,
    Decision,
    Mode,
    Permissions,
    Risk,
    ToolPolicy,
    decide,
)
from consortium.harness.permissions.review import (
    Approve,
    Edit,
    Reject,
    ReviewDecision,
    ReviewItem,
)
from consortium.harness.permissions.tagging import risk, tool_policy
from consortium.harness.simulated_tools import (
    classify_command,
    classify_read,
    simulated_tools,
)
from tests.harness_tests.fakes import ScriptedModel, tool_call, tool_calls

# The decision table, cell by cell.


@pytest.mark.parametrize(
    ("risk_level", "mode", "expected"),
    [
        (Risk.SAFE, Mode.ALLOW_ALL, Decision.ALLOW),
        (Risk.SAFE, Mode.ASK_RISKY, Decision.ALLOW),
        (Risk.SAFE, Mode.ASK_ALL, Decision.ASK),
        (Risk.RISKY, Mode.ALLOW_ALL, Decision.ALLOW),
        (Risk.RISKY, Mode.ASK_RISKY, Decision.ASK),
        (Risk.RISKY, Mode.ASK_ALL, Decision.ASK),
        (Risk.FORBIDDEN, Mode.ALLOW_ALL, Decision.DENY),
        (Risk.FORBIDDEN, Mode.ASK_RISKY, Decision.DENY),
        (Risk.FORBIDDEN, Mode.ASK_ALL, Decision.DENY),
    ],
)
def test_the_decision_comes_from_the_risk_and_the_mode(risk_level, mode, expected):
    assert decide(risk_level, mode) is expected


@pytest.mark.parametrize("risk_level", list(Risk))
@pytest.mark.parametrize("mode", list(Mode))
def test_the_bypass_flag_allows_every_call(risk_level, mode):
    assert decide(risk_level, mode, bypass=True) is Decision.ALLOW


# Classifying fails closed.


def _risky_if_flagged(args: Mapping[str, Any]) -> Classification:
    if args.get("flag"):
        return Classification(Risk.RISKY, "flagged")
    return Classification(Risk.SAFE, "plain")


def test_a_tool_without_rules_counts_as_risky():
    classification = ToolPolicy({}).classify("mystery", {})
    assert classification.risk is Risk.RISKY
    assert "'mystery' has no risk rules" in classification.reason


def test_a_classifier_that_raises_makes_the_call_risky():
    def broken(args: Mapping[str, Any]) -> Classification:
        raise KeyError("path")

    assert ToolPolicy({"t": broken}).classify("t", {}).risk is Risk.RISKY


def test_a_classifier_that_returns_something_else_makes_the_call_risky():
    policy = ToolPolicy({"t": lambda args: Risk.SAFE})  # type: ignore[dict-item]
    assert policy.classify("t", {}).risk is Risk.RISKY


def test_a_classifier_decides_from_the_arguments():
    policy = ToolPolicy({"t": _risky_if_flagged})
    assert policy.classify("t", {"flag": True}).risk is Risk.RISKY
    assert policy.classify("t", {"flag": False}).risk is Risk.SAFE


# Tags carried by the tools.


def test_tools_tag_their_own_risk():
    @risk(Risk.SAFE)
    @tool
    def look(target: str) -> str:
        """Look."""
        return target

    @risk(_risky_if_flagged)
    @tool
    def poke(flag: bool) -> str:
        """Poke."""
        return "poked"

    @tool
    def untagged() -> str:
        """Untagged."""
        return ""

    policy = tool_policy([look, poke, untagged])
    assert policy.classify("look", {"target": "x"}).risk is Risk.SAFE
    assert policy.classify("poke", {"flag": True}).risk is Risk.RISKY
    assert policy.classify("poke", {"flag": False}).risk is Risk.SAFE
    assert policy.classify("untagged", {}).risk is Risk.RISKY
    # The tagged tool still works as before.
    assert look.invoke({"target": "x"}) == "x"


def test_a_tag_keeps_the_tools_own_metadata():
    @tool
    def look(target: str) -> str:
        """Look."""
        return target

    look.metadata = {"owner": "tests"}
    tagged = risk(Risk.SAFE)(look)

    assert tagged.metadata["owner"] == "tests"
    assert tool_policy([tagged]).classify("look", {}).risk is Risk.SAFE


def test_every_simulated_tool_is_tagged():
    tools = simulated_tools()
    policy = tool_policy(tools)
    for simulated in tools:
        reason = policy.classify(simulated.name, {}).reason
        assert "has no risk rules" not in reason


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ("whoami", Risk.SAFE),
        ("ls -la", Risk.SAFE),
        ("ls; rm notes.txt", Risk.RISKY),
        ("ls\nrm notes.txt", Risk.RISKY),
        ("echo ok\r\nrm -rf build", Risk.RISKY),
        ("echo hi > notes.txt", Risk.RISKY),
        ("echo $(cat .env)", Risk.RISKY),
        ("rm notes.txt", Risk.RISKY),
        ("git push", Risk.RISKY),
        ("rm -rf /", Risk.FORBIDDEN),
        ("sudo rm -rf --no-preserve-root /", Risk.FORBIDDEN),
        ("rm -rf ~", Risk.FORBIDDEN),
        ("rm -rf /*", Risk.FORBIDDEN),
        ("rm -rf ~/*", Risk.FORBIDDEN),
        ("rm -rf $HOME", Risk.FORBIDDEN),
        ("rm -rf $HOME/*", Risk.FORBIDDEN),
        ("mkfs.ext4 /dev/sda1", Risk.FORBIDDEN),
        ("dd if=/dev/zero of=/dev/sda", Risk.FORBIDDEN),
    ],
)
def test_shell_commands_are_classified_by_what_they_do(command, expected):
    assert classify_command({"command": command}).risk is expected


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("README.md", Risk.SAFE),
        ("src/app.py", Risk.SAFE),
        (".env", Risk.RISKY),
        ("config/.env.production", Risk.RISKY),
        ("~/.ssh/id_rsa", Risk.RISKY),
        ("C:\\Users\\me\\.ssh\\id_ed25519", Risk.RISKY),
    ],
)
def test_reading_a_file_that_may_hold_secrets_is_risky(path, expected):
    assert classify_read({"path": path}).risk is expected


# The session's permissions.


def test_a_call_approved_for_the_session_is_allowed_again():
    permissions = Permissions(Mode.ASK_RISKY)
    risky = Classification(Risk.RISKY, "risky")
    permissions.approve_for_session("run_shell", {"command": "make"})

    again = permissions.verdict("run_shell", {"command": "make"}, risky)
    other = permissions.verdict("run_shell", {"command": "make clean"}, risky)

    assert (again.decision, again.approved_for_session) == (Decision.ALLOW, True)
    assert other.decision is Decision.ASK


def test_approving_for_the_session_never_allows_a_forbidden_call():
    permissions = Permissions(Mode.ASK_RISKY)
    permissions.approve_for_session("run_shell", {"command": "rm -rf /"})
    forbidden = Classification(Risk.FORBIDDEN, "no")
    verdict = permissions.verdict("run_shell", {"command": "rm -rf /"}, forbidden)
    assert verdict.decision is Decision.DENY


def test_the_mode_can_change_while_the_harness_runs():
    permissions = Permissions(Mode.ASK_RISKY)
    risky = Classification(Risk.RISKY, "risky")
    permissions.mode = Mode.ALLOW_ALL
    assert permissions.verdict("t", {}, risky).decision is Decision.ALLOW


# Through the agent graph: the simulated tools, a scripted model, and a reviewer.


class _Reviewer:
    """Answers each review with the next scripted decision, and records the items."""

    def __init__(self, *decisions: ReviewDecision) -> None:
        self.decisions = list(decisions)
        self.items: list[ReviewItem] = []

    async def __call__(self, item: ReviewItem) -> ReviewDecision:
        self.items.append(item)
        return self.decisions.pop(0)


def _engine(
    model: ScriptedModel, mode: Mode = Mode.ASK_RISKY, *, bypass: bool = False
) -> Engine:
    with patch("consortium.harness.engine.load_model", return_value=model):
        return Engine(
            config_path="config.yaml", permissions=Permissions(mode, bypass=bypass)
        )


def _ask(engine: Engine, reviewer: _Reviewer, prompt: str = "Go.") -> str:
    return asyncio.run(engine.arun(prompt, reviewer))


def _tool_results(engine: Engine) -> list[tuple[str, str]]:
    return [
        (message.status, message.text)
        for message in engine.history
        if isinstance(message, ToolMessage)
    ]


def test_a_safe_call_runs_without_asking():
    engine = _engine(
        ScriptedModel.replying(tool_call("run_shell", {"command": "whoami"}), "Done.")
    )
    reviewer = _Reviewer()

    assert _ask(engine, reviewer) == "Done."

    assert reviewer.items == []
    assert _tool_results(engine) == [("success", "(simulated) Ran: whoami")]


def test_a_risky_call_waits_for_approval():
    engine = _engine(
        ScriptedModel.replying(
            tool_call("write_file", {"path": "a.txt", "content": "hi"}), "Written."
        )
    )
    reviewer = _Reviewer(Approve())

    assert _ask(engine, reviewer) == "Written."

    (item,) = reviewer.items
    assert (item.tool, dict(item.args)) == (
        "write_file",
        {"path": "a.txt", "content": "hi"},
    )
    assert item.classification == Classification(
        Risk.RISKY, "'write_file' is tagged risky."
    )
    assert _tool_results(engine) == [
        ("success", "(simulated) Wrote 2 characters to a.txt.")
    ]


def test_a_rejected_call_does_not_run_and_the_model_hears_why():
    engine = _engine(
        ScriptedModel.replying(
            tool_call("run_shell", {"command": "git push"}), "Understood."
        )
    )
    reviewer = _Reviewer(Reject("Not on a Friday."))

    _ask(engine, reviewer)

    ((status, text),) = _tool_results(engine)
    assert status == "error"
    assert "Not on a Friday." in text
    assert "(simulated)" not in text


def test_an_edited_call_runs_with_the_reviewers_arguments():
    engine = _engine(
        ScriptedModel.replying(
            tool_call("run_shell", {"command": "rm -r build"}), "Cleaned."
        )
    )
    reviewer = _Reviewer(Edit({"command": "rm -r build/tmp"}))

    _ask(engine, reviewer)

    ((status, text),) = _tool_results(engine)
    assert status == "success"
    assert text.endswith("(simulated) Ran: rm -r build/tmp")
    assert "human reviewer replaced this tool call" in text


def test_an_edit_into_a_forbidden_call_is_refused():
    engine = _engine(
        ScriptedModel.replying(tool_call("run_shell", {"command": "rm -r build"}), "?")
    )
    reviewer = _Reviewer(Edit({"command": "rm -rf /"}))

    _ask(engine, reviewer)

    ((status, text),) = _tool_results(engine)
    assert status == "error"
    assert "permission policy refused this call" in text


def test_the_reviewer_can_check_an_edit_before_answering():
    engine = _engine(
        ScriptedModel.replying(tool_call("run_shell", {"command": "rm a"}), "Done.")
    )
    reviewer = _Reviewer(Approve())

    _ask(engine, reviewer)

    (item,) = reviewer.items
    assert item.recheck({"command": "rm -rf /"}).decision is Decision.DENY
    assert item.recheck({"command": "whoami"}).decision is Decision.ALLOW


@pytest.mark.parametrize("mode", list(Mode))
def test_a_forbidden_call_is_refused_in_every_mode_without_asking(mode):
    engine = _engine(
        ScriptedModel.replying(tool_call("run_shell", {"command": "rm -rf /"}), "Ok."),
        mode,
    )
    reviewer = _Reviewer()

    _ask(engine, reviewer)

    assert reviewer.items == []
    ((status, text),) = _tool_results(engine)
    assert status == "error"
    assert "It would destroy the system" in text


def test_the_bypass_flag_runs_a_forbidden_call():
    engine = _engine(
        ScriptedModel.replying(tool_call("run_shell", {"command": "rm -rf /"}), "Ok."),
        bypass=True,
    )
    reviewer = _Reviewer()

    _ask(engine, reviewer)

    assert reviewer.items == []
    assert _tool_results(engine) == [("success", "(simulated) Ran: rm -rf /")]


def test_ask_all_asks_even_for_a_safe_call():
    engine = _engine(
        ScriptedModel.replying(tool_call("list_files", {"directory": "."}), "Ok."),
        Mode.ASK_ALL,
    )
    reviewer = _Reviewer(Approve())

    _ask(engine, reviewer)

    assert [item.tool for item in reviewer.items] == ["list_files"]


def test_allow_all_runs_a_risky_call_without_asking():
    engine = _engine(
        ScriptedModel.replying(
            tool_call("write_file", {"path": "a", "content": ""}), "Ok."
        ),
        Mode.ALLOW_ALL,
    )
    reviewer = _Reviewer()

    _ask(engine, reviewer)

    assert reviewer.items == []
    assert _tool_results(engine)[0][0] == "success"


def test_a_call_approved_for_the_session_is_not_asked_about_again():
    call = ("run_shell", {"command": "make test"})
    engine = _engine(
        ScriptedModel.replying(tool_calls(call), "First.", tool_calls(call), "Second.")
    )
    reviewer = _Reviewer(Approve(for_session=True))

    _ask(engine, reviewer)
    _ask(engine, reviewer)

    assert len(reviewer.items) == 1
    assert [status for status, _ in _tool_results(engine)] == ["success", "success"]


def test_approving_one_of_two_same_calls_for_the_session_still_asks_about_the_other():
    # The two calls are reviewed together, as one pause: approving the first for the
    # session must not change whether the second needed review.
    call = ("run_shell", {"command": "make test"})
    engine = _engine(ScriptedModel.replying(tool_calls(call, call), "Both."))
    reviewer = _Reviewer(Approve(for_session=True), Reject("Once is enough."))

    _ask(engine, reviewer)

    assert len(reviewer.items) == 2
    # A rejection is answered at once, ahead of the results of the calls that ran.
    assert sorted(status for status, _ in _tool_results(engine)) == [
        "error",
        "success",
    ]


def test_a_review_cancelled_partway_leaves_no_approval_for_the_session():
    first = ("run_shell", {"command": "rm a"})
    engine = _engine(
        ScriptedModel.replying(
            tool_calls(first, ("run_shell", {"command": "rm b"})),
            tool_calls(first),
            "Done.",
        )
    )

    class _ApproveThenCancel(_Reviewer):
        async def __call__(self, item: ReviewItem) -> ReviewDecision:
            if self.items:
                self.items.append(item)
                raise asyncio.CancelledError
            return await super().__call__(item)

    with pytest.raises(asyncio.CancelledError):
        _ask(engine, _ApproveThenCancel(Approve(for_session=True)))

    reviewer = _Reviewer(Reject("No."))
    _ask(engine, reviewer)
    assert [dict(item.args) for item in reviewer.items] == [{"command": "rm a"}]


def _call(name: str, args: dict[str, Any], call_id: str | None) -> dict[str, Any]:
    return {"name": name, "args": args, "id": call_id}


@pytest.mark.parametrize("call_id", ["", None])
def test_an_edit_applies_to_a_call_without_an_id(call_id):
    engine = _engine(
        ScriptedModel.replying(
            AIMessage(
                content="",
                tool_calls=[_call("run_shell", {"command": "rm -r build"}, call_id)],
            ),
            "Cleaned.",
        )
    )

    _ask(engine, _Reviewer(Edit({"command": "rm -r build/tmp"})))

    ((status, text),) = _tool_results(engine)
    assert status == "success"
    assert text.endswith("(simulated) Ran: rm -r build/tmp")


def test_calls_that_share_an_id_are_each_reviewed_and_answered():
    engine = _engine(
        ScriptedModel.replying(
            AIMessage(
                content="",
                tool_calls=[
                    _call("list_files", {"directory": "."}, "dup"),
                    _call("run_shell", {"command": "rm a"}, "dup"),
                    _call("run_shell", {"command": "rm b"}, "dup"),
                ],
            ),
            "Done.",
        )
    )
    reviewer = _Reviewer(Edit({"command": "rm a.tmp"}), Reject("Not b."))

    _ask(engine, reviewer)

    results = sorted(_tool_results(engine))
    assert len(results) == 3
    assert [status for status, _ in results] == ["error", "success", "success"]
    texts = [text for _, text in results]
    # The edit ran once, and only in place of the call it was made for.
    assert sum(text.endswith("(simulated) Ran: rm a.tmp") for text in texts) == 1
    assert any(text.startswith("(simulated) .:") for text in texts)
    assert any("Not b." in text for text in texts)
    # Every call the model made has its own result in the history.
    (ai,) = [m for m in engine.history if isinstance(m, AIMessage) and m.tool_calls]
    answered = {m.tool_call_id for m in engine.history if isinstance(m, ToolMessage)}
    assert answered == {call["id"] for call in ai.tool_calls}


def test_only_the_calls_that_need_approval_are_reviewed():
    engine = _engine(
        ScriptedModel.replying(
            tool_calls(
                ("list_files", {"directory": "."}),
                ("run_shell", {"command": "rm notes.txt"}),
                ("run_shell", {"command": "rm -rf /"}),
            ),
            "Done.",
        )
    )
    reviewer = _Reviewer(Approve())

    _ask(engine, reviewer)

    assert [dict(item.args) for item in reviewer.items] == [{"command": "rm notes.txt"}]
    assert [status for status, _ in _tool_results(engine)] == [
        "success",
        "success",
        "error",
    ]


def test_without_the_ui_a_call_that_needs_approval_is_rejected():
    engine = _engine(
        ScriptedModel.replying(tool_call("run_shell", {"command": "make"}), "Sorry.")
    )

    assert engine.run(prompt="Build it.") == "Sorry."

    ((status, text),) = _tool_results(engine)
    assert status == "error"
    assert "without its interactive UI" in text
