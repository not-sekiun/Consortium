import json
from typing import Any

import pytest
from prompt_toolkit.formatted_text import fragment_list_to_text

from consortium.harness.permissions.policy import (
    Classification,
    Decision,
    Risk,
    Verdict,
)
from consortium.harness.permissions.review import (
    Approve,
    Edit,
    Reject,
    ReviewDecision,
    ReviewItem,
)
from consortium.harness.ui.review_prompt import ask_review
from consortium.harness.ui.terminal import ASCII_SYMBOLS

pytestmark = pytest.mark.anyio


def _recheck(args: Any) -> Verdict:
    if args.get("command") == "rm -rf /":
        return Verdict(
            Classification(Risk.FORBIDDEN, "It would destroy the system."),
            Decision.DENY,
        )
    return Verdict(Classification(Risk.SAFE, "It only reads."), Decision.ALLOW)


# Reviews a call that runs `rm notes.txt`, answering each question in turn. Returns the
# decision, and what had been shown when the first question was asked.
async def _review(*answers: str) -> tuple[ReviewDecision, str]:
    remaining = list(answers)
    shown: list[str] = []
    shown_when_asked: list[str] = []

    async def ask(
        message: str,
        default: str = "",
        is_password: bool = False,
        guard_typeahead: bool = False,
    ) -> str:
        shown_when_asked.append("\n".join(shown))
        return remaining.pop(0)

    decision = await ask_review(
        ReviewItem(
            "run_shell",
            {"command": "rm notes.txt"},
            Classification(Risk.RISKY, "A shell command can change the system."),
            recheck=_recheck,
        ),
        symbols=ASCII_SYMBOLS,
        columns=lambda: 80,
        emit=lambda fragments: shown.append(fragment_list_to_text(fragments)),
        error=shown.append,
        ask=ask,
    )
    assert remaining == []
    return decision, shown_when_asked[0]


async def test_the_call_is_shown_before_asking_about_it():
    _, shown = await _review("a")

    for part in ("run_shell", "risky", "can change the system", "rm notes.txt"):
        assert part in shown


@pytest.mark.parametrize(
    ("answers", "decision"),
    [
        (["yes"], Approve()),
        (["s"], Approve(for_session=True)),
        (["r", "Not today."], Reject("Not today.")),
        (["reject", ""], Reject("")),
        (["e", json.dumps({"command": "ls"})], Edit({"command": "ls"})),
    ],
)
async def test_the_answer_decides_the_call(answers, decision):
    assert (await _review(*answers))[0] == decision


# Each of these is followed by a rejection, which only counts if it was asked again.
@pytest.mark.parametrize(
    "answers",
    [
        ["maybe"],
        [""],
        ["e", "not json"],
        ["e", '["ls"]'],
        ["e", json.dumps({"command": "rm -rf /"})],  # an edit into a forbidden call
    ],
)
async def test_an_answer_that_cannot_be_used_is_asked_again(answers):
    assert (await _review(*answers, "r", "No."))[0] == Reject("No.")
