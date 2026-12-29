import asyncio
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from langchain.messages import AIMessage, ToolMessage
from langchain.tools import tool

from consortium.harness.engine import Engine
from consortium.harness.exceptions import ModelConfigError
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
from consortium.harness.permissions.rules import compile_rules
from consortium.harness.permissions.tagging import risk, tool_policy
from consortium.harness.servers import Servers
from consortium.harness.tools.consortium_tools import build_consortium_tools
from consortium.harness.tools.file_tools import Workspace, build_file_tools
from consortium.harness.tools.shell_tool import build_shell_tool
from tests.harness_tests.fakes import (
    ScriptedModel,
    act,
    harness_config,
    tool_call,
    tool_calls,
)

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


# Through the agent graph: a harmless tool, a scripted model, and a reviewer.


class _Reviewer:
    """Answers each review with the next scripted decision, and records the items."""

    def __init__(self, *decisions: ReviewDecision) -> None:
        self.decisions = list(decisions)
        self.items: list[ReviewItem] = []

    async def __call__(self, item: ReviewItem) -> ReviewDecision:
        self.items.append(item)
        return self.decisions.pop(0)


def _engine(
    model: ScriptedModel,
    mode: Mode = Mode.ASK_RISKY,
    *,
    bypass: bool = False,
    rules: list[dict[str, Any]] | None = None,
    provider: str = "ollama",
    **limits: Any,
) -> Engine:
    config = harness_config(rules=rules or [], **limits)
    config.llm.provider = provider
    with (
        patch("consortium.harness.engine.load_config", return_value=config),
        patch("consortium.harness.engine.load_model", return_value=model),
    ):
        return Engine(
            config_path="config.yaml",
            permissions=Permissions(mode, bypass=bypass),
            tools=[act],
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
        ScriptedModel.replying(tool_call("act", {"command": "safe whoami"}), "Done.")
    )
    reviewer = _Reviewer()

    assert _ask(engine, reviewer) == "Done."

    assert reviewer.items == []
    assert _tool_results(engine) == [("success", "Did: safe whoami")]


def test_a_risky_call_waits_for_approval():
    engine = _engine(
        ScriptedModel.replying(tool_call("act", {"command": "risky write"}), "Written.")
    )
    reviewer = _Reviewer(Approve())

    assert _ask(engine, reviewer) == "Written."

    (item,) = reviewer.items
    assert (item.tool, dict(item.args)) == (
        "act",
        {"command": "risky write"},
    )
    assert item.classification == Classification(
        Risk.RISKY, "The command says it is risky."
    )
    assert _tool_results(engine) == [("success", "Did: risky write")]


def test_a_rejected_call_does_not_run_and_the_model_hears_why():
    engine = _engine(
        ScriptedModel.replying(
            tool_call("act", {"command": "risky git push"}), "Understood."
        )
    )
    reviewer = _Reviewer(Reject("Not on a Friday."))

    _ask(engine, reviewer)

    ((status, text),) = _tool_results(engine)
    assert status == "error"
    assert "Not on a Friday." in text
    assert "Did:" not in text


def test_an_edited_call_runs_with_the_reviewers_arguments():
    engine = _engine(
        ScriptedModel.replying(
            tool_call("act", {"command": "risky rm -r build"}), "Cleaned."
        )
    )
    reviewer = _Reviewer(Edit({"command": "risky rm -r build/tmp"}))

    _ask(engine, reviewer)

    ((status, text),) = _tool_results(engine)
    assert status == "success"
    assert text.endswith("Did: risky rm -r build/tmp")
    assert "human reviewer replaced this tool call" in text


def test_an_edit_into_a_forbidden_call_is_refused():
    engine = _engine(
        ScriptedModel.replying(tool_call("act", {"command": "risky rm -r build"}), "?")
    )
    reviewer = _Reviewer(Edit({"command": "forbidden rm"}))

    _ask(engine, reviewer)

    ((status, text),) = _tool_results(engine)
    assert status == "error"
    assert "permission policy refused this call" in text


def test_the_reviewer_can_check_an_edit_before_answering():
    engine = _engine(
        ScriptedModel.replying(tool_call("act", {"command": "risky rm a"}), "Done.")
    )
    reviewer = _Reviewer(Approve())

    _ask(engine, reviewer)

    (item,) = reviewer.items
    assert item.recheck({"command": "forbidden rm"}).decision is Decision.DENY
    assert item.recheck({"command": "safe whoami"}).decision is Decision.ALLOW


@pytest.mark.parametrize("mode", list(Mode))
def test_a_forbidden_call_is_refused_in_every_mode_without_asking(mode):
    engine = _engine(
        ScriptedModel.replying(tool_call("act", {"command": "forbidden rm"}), "Ok."),
        mode,
    )
    reviewer = _Reviewer()

    _ask(engine, reviewer)

    assert reviewer.items == []
    ((status, text),) = _tool_results(engine)
    assert status == "error"
    assert "permission policy refused this call" in text


def test_the_bypass_flag_runs_a_forbidden_call():
    engine = _engine(
        ScriptedModel.replying(tool_call("act", {"command": "forbidden rm"}), "Ok."),
        bypass=True,
    )
    reviewer = _Reviewer()

    _ask(engine, reviewer)

    assert reviewer.items == []
    assert _tool_results(engine) == [("success", "Did: forbidden rm")]


def test_ask_all_asks_even_for_a_safe_call():
    engine = _engine(
        ScriptedModel.replying(tool_call("act", {"command": "safe list"}), "Ok."),
        Mode.ASK_ALL,
    )
    reviewer = _Reviewer(Approve())

    _ask(engine, reviewer)

    assert [item.tool for item in reviewer.items] == ["act"]


def test_allow_all_runs_a_risky_call_without_asking():
    engine = _engine(
        ScriptedModel.replying(tool_call("act", {"command": "risky write"}), "Ok."),
        Mode.ALLOW_ALL,
    )
    reviewer = _Reviewer()

    _ask(engine, reviewer)

    assert reviewer.items == []
    assert _tool_results(engine)[0][0] == "success"


def test_a_call_approved_for_the_session_is_not_asked_about_again():
    call = ("act", {"command": "risky make test"})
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
    call = ("act", {"command": "risky make test"})
    engine = _engine(ScriptedModel.replying(tool_calls(call, call), "Both."))
    reviewer = _Reviewer(Approve(for_session=True), Reject("Once is enough."))

    _ask(engine, reviewer)

    assert len(reviewer.items) == 2
    # A rejection is answered at once, ahead of the results of the calls that ran.
    assert sorted(status for status, _ in _tool_results(engine)) == [
        "error",
        "success",
    ]


def test_a_declined_call_is_not_reviewed_again_in_the_same_turn():
    call = ("act", {"command": "risky make test"})
    engine = _engine(
        ScriptedModel.replying(
            tool_calls(call), tool_calls(call), "Declined.", tool_calls(call), "Run."
        )
    )
    reviewer = _Reviewer(Reject("Not now."), Approve())

    _ask(engine, reviewer)
    assert [status for status, _ in _tool_results(engine)] == ["error", "error"]
    assert "Not now." in _tool_results(engine)[0][1]
    assert len(reviewer.items) == 1

    # The operator can ask for it again.
    _ask(engine, reviewer)
    assert len(reviewer.items) == 2
    assert _tool_results(engine)[-1][0] == "success"


class _BindingModel(ScriptedModel):
    """Records the tools each answer could use, and the choice it had."""

    bound: list[tuple[int, Any]]

    def bind_tools(self, tools: Any, **kwargs: Any) -> ScriptedModel:
        self.bound.append((len(tools), kwargs.get("tool_choice")))
        return self


@pytest.mark.parametrize("provider", ["ollama", "openai", "anthropic"])
@pytest.mark.parametrize(
    ("command", "limit"),
    [("risky make test", 50), ("safe ls", 2)],
    ids=["repeats a declined call", "uses up its calls"],
)
def test_a_stuck_model_has_to_answer_without_tools(
    command: str, limit: int, provider: str
) -> None:
    call = ("act", {"command": command})
    model = _BindingModel(
        messages=iter([tool_calls(call), tool_calls(call), AIMessage("Not done.")]),
        bound=[],
    )
    engine = _engine(model, provider=provider, max_tool_calls_per_turn=limit)

    assert _ask(engine, _Reviewer(Reject("No."))) == "Not done."

    usable, last = [(1, None), (1, None)], [(1, {"type": "none"})]
    # Anthropic needs the tools that the conversation used, but can forbid their use.
    assert model.bound == usable + (last if provider == "anthropic" else [])
    # The model was told, and the conversation does not keep the notice.
    notice = model.prompts[-1][-1].text
    assert notice not in [message.text for message in engine.history]


def test_a_review_cancelled_partway_leaves_no_approval_for_the_session():
    first = ("act", {"command": "risky rm a"})
    engine = _engine(
        ScriptedModel.replying(
            tool_calls(first, ("act", {"command": "risky rm b"})),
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
    assert [dict(item.args) for item in reviewer.items] == [{"command": "risky rm a"}]


def _call(name: str, args: dict[str, Any], call_id: str | None) -> dict[str, Any]:
    return {"name": name, "args": args, "id": call_id}


@pytest.mark.parametrize("call_id", ["", None])
def test_an_edit_applies_to_a_call_without_an_id(call_id):
    engine = _engine(
        ScriptedModel.replying(
            AIMessage(
                content="",
                tool_calls=[_call("act", {"command": "risky rm -r build"}, call_id)],
            ),
            "Cleaned.",
        )
    )

    _ask(engine, _Reviewer(Edit({"command": "risky rm -r build/tmp"})))

    ((status, text),) = _tool_results(engine)
    assert status == "success"
    assert text.endswith("Did: risky rm -r build/tmp")


def test_calls_that_share_an_id_are_each_reviewed_and_answered():
    engine = _engine(
        ScriptedModel.replying(
            AIMessage(
                content="",
                tool_calls=[
                    _call("act", {"command": "safe list"}, "dup"),
                    _call("act", {"command": "risky rm a"}, "dup"),
                    _call("act", {"command": "risky rm b"}, "dup"),
                ],
            ),
            "Done.",
        )
    )
    reviewer = _Reviewer(Edit({"command": "risky rm a.tmp"}), Reject("Not b."))

    _ask(engine, reviewer)

    results = sorted(_tool_results(engine))
    assert len(results) == 3
    assert [status for status, _ in results] == ["error", "success", "success"]
    texts = [text for _, text in results]
    # The edit ran once, and only in place of the call it was made for.
    assert sum(text.endswith("Did: risky rm a.tmp") for text in texts) == 1
    assert any(text == "Did: safe list" for text in texts)
    assert any("Not b." in text for text in texts)
    # Every call the model made has its own result in the history.
    (ai,) = [m for m in engine.history if isinstance(m, AIMessage) and m.tool_calls]
    answered = {m.tool_call_id for m in engine.history if isinstance(m, ToolMessage)}
    assert answered == {call["id"] for call in ai.tool_calls}


def test_only_the_calls_that_need_approval_are_reviewed():
    engine = _engine(
        ScriptedModel.replying(
            tool_calls(
                ("act", {"command": "safe list"}),
                ("act", {"command": "risky rm notes.txt"}),
                ("act", {"command": "forbidden rm"}),
            ),
            "Done.",
        )
    )
    reviewer = _Reviewer(Approve())

    _ask(engine, reviewer)

    assert [dict(item.args) for item in reviewer.items] == [
        {"command": "risky rm notes.txt"}
    ]
    assert [status for status, _ in _tool_results(engine)] == [
        "success",
        "success",
        "error",
    ]


def test_without_the_ui_a_call_that_needs_approval_is_rejected():
    engine = _engine(
        ScriptedModel.replying(tool_call("act", {"command": "risky make"}), "Sorry.")
    )

    assert engine.run(prompt="Build it.") == "Sorry."

    ((status, text),) = _tool_results(engine)
    assert status == "error"
    assert "without its interactive UI" in text


# The operator's rules, from the `permissions:` block of the harness config.


def _policy(*rules: dict[str, Any]):
    # Only classified, never run.
    root = Path("workspace")
    workspace = Workspace(root=root, protected=[])
    tools = [
        *build_file_tools(
            workspace=workspace,
            classify_read=lambda path: workspace.classify_read({"path": path}),
        ),
        build_shell_tool(root=root, timeout_seconds=1),
    ]
    config = harness_config(rules=list(rules))
    return tool_policy(tools, compile_rules(config.permissions.rules, tools))


def _risk_of(policy, tool: str, **args: Any) -> Risk:
    return policy.classify(tool, args).risk


def test_a_rule_overrides_the_tools_own_risk():
    policy = _policy(
        {"tool": "write_file", "when": {"path": {"glob": "notes/**"}}, "risk": "safe"}
    )
    assert _risk_of(policy, "write_file", path="notes/a/b.md", content="") is Risk.SAFE
    assert _risk_of(policy, "write_file", path="src/app.py", content="") is Risk.RISKY
    classification = policy.classify("write_file", {"path": "notes/x", "content": ""})
    # The reviewer still sees what the tool said of the call.
    assert classification.reason.startswith("It creates ")
    assert classification.reason.endswith("Rule 1 of the harness config makes it safe.")


def test_the_first_matching_rule_wins():
    policy = _policy(
        {"tool": "run_shell", "when": {"command": {"prefix": "make"}}, "risk": "safe"},
        {"tool": "run_shell", "risk": "forbidden"},
    )
    assert _risk_of(policy, "run_shell", command="make test") is Risk.SAFE
    assert _risk_of(policy, "run_shell", command="git push") is Risk.FORBIDDEN


def test_no_rule_lets_through_a_call_its_tool_forbids():
    policy = _policy({"tool": "run_shell", "risk": "safe"})
    assert _risk_of(policy, "run_shell", command="rm -rf /") is Risk.FORBIDDEN
    assert _risk_of(policy, "run_shell", command="git push") is Risk.SAFE


@pytest.mark.parametrize(
    "command",
    [
        "git status; rm -rf build",
        "git status && rm -rf build",
        "git status | sh",
        "git status > out.txt",
        "git status `rm x`",
        "git status $(rm x)",
        "git status (rm x)",
        "git status $pid.ForEach{calc}",
        "git status $[x]",
        "git status\nrm -rf build",
    ],
)
def test_a_rule_that_makes_calls_safe_never_matches_a_chained_command(command):
    policy = _policy(
        {
            "tool": "run_shell",
            "when": {"command": {"regex": "^git status"}},
            "risk": "safe",
        }
    )
    assert _risk_of(policy, "run_shell", command="git status -s") is Risk.SAFE
    assert _risk_of(policy, "run_shell", command=command) is Risk.RISKY


def test_a_rule_that_tightens_still_matches_a_chained_command():
    policy = _policy(
        {
            "tool": "run_shell",
            "when": {"command": {"regex": "git push"}},
            "risk": "forbidden",
        }
    )
    assert _risk_of(policy, "run_shell", command="ls; git push") is Risk.FORBIDDEN


@pytest.mark.parametrize(
    ("match", "value", "expected"),
    [
        ({"eq": "a.txt"}, "a.txt", True),
        ({"eq": "a.txt"}, "b.txt", False),
        ({"in": ["a.txt", "b.txt"]}, "b.txt", True),
        ({"in": ["a.txt"]}, "c.txt", False),
        ({"prefix": "docs/"}, "docs/x.md", True),
        ({"prefix": "docs/"}, "src/docs/x.md", False),
        ({"regex": r"\.md$"}, "src/x.md", True),
        ({"regex": r"\.md$"}, "src/x.py", False),
        ({"glob": "**/*.pem"}, "keys/server.pem", True),
        ({"glob": "**/*.pem"}, "server.pem", True),
        ({"glob": ["*.key", "**/*.pem"]}, "a.key", True),
        ({"glob": "keys/*"}, "keys\\server.pem", True),
        ({"glob": "keys/*"}, "keys/sub/server.pem", False),
        ({"glob": "keys\\*.pem"}, "keys/server.pem", True),
        ({"glob": "**/*.pem"}, "/server.pem", True),
        ({"glob": "**/*.pem"}, "C:\\keys\\server.pem", True),
        ({"glob": "**/*.pem"}, "./server.pem", True),
        ({"glob": "**/*.pem"}, "keys/SERVER.PEM", True),
        ({"glob": "keys/*.pem"}, "keys/sub/../server.pem", True),
        ({"glob": "keys/**"}, "keys/../.env", False),
        ({"glob": "."}, "", False),
    ],
)
def test_argument_matches(match, value, expected):
    # Not read_file, which forbids some of these paths by itself.
    @risk(Risk.SAFE)
    @tool
    def look(path: str) -> str:
        """Look."""
        return path

    config = harness_config(
        rules=[{"tool": "look", "when": {"path": match}, "risk": "forbidden"}]
    )
    policy = tool_policy([look], compile_rules(config.permissions.rules, [look]))
    assert (_risk_of(policy, "look", path=value) is Risk.FORBIDDEN) is expected


@pytest.mark.parametrize(
    "path", ["notes/../.env", "notes\\..\\.env", "notes/../../etc/passwd", "NOTES/a.md"]
)
def test_a_rule_that_makes_paths_safe_cannot_be_walked_out_of(path):
    policy = _policy(
        {"tool": "write_file", "when": {"path": {"glob": "notes/**"}}, "risk": "safe"}
    )
    assert _risk_of(policy, "write_file", path="notes/a.md", content="") is Risk.SAFE
    assert _risk_of(policy, "write_file", path=path, content="") is not Risk.SAFE


def test_a_rule_tests_the_default_of_an_argument_the_model_left_out():
    policy = _policy(
        {"tool": "list_files", "when": {"directory": {"eq": "."}}, "risk": "forbidden"}
    )
    assert _risk_of(policy, "list_files") is Risk.FORBIDDEN
    assert _risk_of(policy, "list_files", directory="src") is Risk.SAFE


def test_eq_compares_types_as_well_as_values():
    @risk(Risk.RISKY)
    @tool
    def toggle(on: bool) -> str:
        """Toggle."""
        return ""

    config = harness_config(
        rules=[{"tool": "toggle", "when": {"on": {"eq": 1}}, "risk": "safe"}]
    )
    policy = tool_policy([toggle], compile_rules(config.permissions.rules, [toggle]))
    assert policy.classify("toggle", {"on": True}).risk is Risk.RISKY
    assert policy.classify("toggle", {"on": 1}).risk is Risk.SAFE


def test_a_rule_only_matches_a_call_that_has_its_arguments():
    policy = _policy({"tool": "*", "when": {"path": {"glob": "**"}}, "risk": "safe"})
    assert _risk_of(policy, "read_file", path=".env") is Risk.SAFE
    assert _risk_of(policy, "run_shell", command="git push") is Risk.RISKY


def test_a_tool_name_pattern_covers_every_tool_it_matches():
    policy = _policy({"tool": "*_file*", "risk": "forbidden"})
    assert _risk_of(policy, "read_file", path="a") is Risk.FORBIDDEN
    assert _risk_of(policy, "list_files", directory=".") is Risk.FORBIDDEN
    assert _risk_of(policy, "run_shell", command="ls") is Risk.RISKY


def test_a_pattern_may_match_no_tool_yet():
    policy = _policy({"tool": "mcp_*", "risk": "forbidden"})
    assert _risk_of(policy, "run_shell", command="ls") is Risk.RISKY


def test_a_misspelt_tool_stops_the_harness():
    with pytest.raises(ModelConfigError) as raised:
        _policy({"tool": "run_shel", "risk": "safe"})
    message = str(raised.value)
    assert "permissions.rules[1]" in message
    assert "no tool named 'run_shel'" in message
    assert "run_shell" in message


def test_arguments_no_single_tool_has_stop_the_harness():
    with pytest.raises(ModelConfigError) as raised:
        _policy(
            {
                "tool": "*",
                "when": {"path": {"glob": "**"}, "command": {"eq": "ls"}},
                "risk": "forbidden",
            }
        )
    assert "all of the arguments 'path', 'command'" in str(raised.value)


def test_a_misspelt_argument_stops_the_harness():
    with pytest.raises(ModelConfigError) as raised:
        _policy(
            {"tool": "run_shell", "risk": "safe"},
            {"tool": "run_shell", "when": {"cmd": {"eq": "ls"}}, "risk": "safe"},
        )
    assert "permissions.rules[2]" in str(raised.value)
    assert "argument 'cmd'" in str(raised.value)


def test_a_rule_that_raises_makes_the_call_risky():
    def broken(tool: str, args: Mapping[str, Any]) -> Classification | None:
        raise RuntimeError("bug")

    policy = ToolPolicy({"look": lambda args: Classification(Risk.SAFE, "")}, [broken])
    assert policy.classify("look", {}).risk is Risk.RISKY


def test_a_later_rule_still_forbids_a_call_after_one_fails():
    def broken(tool: str, args: Mapping[str, Any]) -> Classification | None:
        raise RuntimeError("bug")

    def returns_junk(tool: str, args: Mapping[str, Any]) -> Classification | None:
        return "safe"  # type: ignore[return-value]

    def allows(tool: str, args: Mapping[str, Any]) -> Classification | None:
        return Classification(Risk.SAFE, "")

    def forbids(tool: str, args: Mapping[str, Any]) -> Classification | None:
        return Classification(Risk.FORBIDDEN, "")

    own = {"look": lambda args: Classification(Risk.SAFE, "")}
    for failing in (broken, returns_junk):
        assert ToolPolicy(own, [failing, forbids]).classify("look", {}).risk is (
            Risk.FORBIDDEN
        )
        assert ToolPolicy(own, [failing, allows]).classify("look", {}).risk is (
            Risk.RISKY
        )


def test_config_rules_apply_through_the_agent_graph():
    engine = _engine(
        ScriptedModel.replying(
            tool_calls(
                ("act", {"command": "risky make"}),
                ("act", {"command": "safe list"}),
            ),
            "Done.",
        ),
        rules=[
            {"tool": "act", "when": {"command": {"eq": "risky make"}}, "risk": "safe"},
            {
                "tool": "act",
                "when": {"command": {"regex": "list"}},
                "risk": "forbidden",
            },
        ],
    )
    reviewer = _Reviewer()

    _ask(engine, reviewer)

    assert reviewer.items == []
    (made, listed) = _tool_results(engine)
    assert made == ("success", "Did: risky make")
    assert listed[0] == "error"
    assert "Rule 2 of the harness config makes it forbidden." in listed[1]


def test_the_shipped_rules_fit_the_consortium_tools():
    from consortium.harness.config import load_config
    from consortium.harness.start_harness import HARNESS_CONFIG_YAML_FILE

    config = load_config(HARNESS_CONFIG_YAML_FILE)
    assert config.servers
    rules = config.permissions.rules
    compile_rules(rules, build_consortium_tools(servers=Servers(config.servers)))
    compile_rules(rules, [])
