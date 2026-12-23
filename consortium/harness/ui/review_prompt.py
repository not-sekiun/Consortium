"""Interactive tool-call approval and JSON argument editing prompts.

Displays a tool call's risk classification and formatted arguments, asks the operator
whether to approve, approve for the session, edit the JSON arguments, or reject, and
re-checks edited arguments against the permission policy before accepting them.
"""

import json
from collections.abc import Callable
from typing import Protocol

from prompt_toolkit.formatted_text import StyleAndTextTuples

from consortium.harness.permissions.policy import Decision
from consortium.harness.permissions.review import (
    Approve,
    Edit,
    Reject,
    ReviewDecision,
    ReviewItem,
)
from consortium.harness.ui.arguments_view import escape_unprintable, format_arguments
from consortium.harness.ui.terminal import Symbols

REVIEW_QUESTION = "[a]pprove, approve for the [s]ession, [e]dit or [r]eject? "


class AskCallback(Protocol):
    """Prompts the operator for one line in the isolated ask pane."""

    async def __call__(
        self,
        message: str,
        default: str = "",
        is_password: bool = False,
        guard_typeahead: bool = False,
    ) -> str: ...


async def ask_review(
    item: ReviewItem,
    *,
    symbols: Symbols,
    columns: Callable[[], int],
    emit: Callable[[StyleAndTextTuples], None],
    error: Callable[[str], None],
    ask: AskCallback,
) -> ReviewDecision:
    """Present `item` to the operator and loop until a valid decision is made."""
    risk = item.classification.risk
    emit(
        [
            ("class:warning", f"{symbols.bullet} "),
            ("class:command", item.tool),
            ("", " needs approval: "),
            (f"class:risk.{risk.value}", risk.value),
        ]
    )
    emit([("class:hint", f"  {escape_unprintable(item.classification.reason)}")])
    emit(
        [
            ("", "\n"),
            *format_arguments(
                args=item.args,
                columns=columns(),
                gutter=symbols.gutter,
            ),
            ("", "\n"),
        ]
    )
    while True:
        answer = (await ask(REVIEW_QUESTION, guard_typeahead=True)).strip().lower()
        if answer in ("a", "approve", "y", "yes"):
            return Approve()
        if answer in ("s", "session"):
            return Approve(for_session=True)
        if answer in ("e", "edit"):
            edit = await _edit_arguments(item, emit=emit, error=error, ask=ask)
            if edit is not None:
                return edit
        elif answer in ("r", "reject", "n", "no"):
            reason = await ask("Reason for the model (optional): ")
            return Reject(reason.strip())
        else:
            error("Answer a, s, e or r.")


async def _edit_arguments(
    item: ReviewItem,
    *,
    emit: Callable[[StyleAndTextTuples], None],
    error: Callable[[str], None],
    ask: AskCallback,
) -> Edit | None:
    text = await ask(
        "Arguments (JSON): ",
        default=json.dumps(dict(item.args), default=str),
        guard_typeahead=True,
    )
    try:
        args = json.loads(text)
    except json.JSONDecodeError:
        error("That is not valid JSON.")
        return None
    if not isinstance(args, dict):
        error("The arguments must be a JSON object.")
        return None
    if item.prepare is not None:
        await item.prepare(args)
    verdict = item.recheck(args)
    reason = escape_unprintable(verdict.classification.reason)
    if verdict.decision is Decision.DENY:
        error(f"Still refused: {reason}")
        return None
    risk = verdict.classification.risk
    emit(
        [
            ("class:hint", "  Edited call: "),
            (f"class:risk.{risk.value}", risk.value),
            ("class:hint", f". {reason}"),
        ]
    )
    return Edit(args)
