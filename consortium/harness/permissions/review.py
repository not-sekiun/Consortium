"""What a person reviewing a tool call sees, and the answers they can give."""

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol

from consortium.harness.permissions.policy import Classification, Verdict


@dataclass(frozen=True)
class ReviewItem:
    """One tool call waiting for approval."""

    tool: str
    args: Mapping[str, Any]
    classification: Classification
    # The verdict the same tool would give other arguments: for checking an edit.
    recheck: Callable[[Mapping[str, Any]], Verdict] = field(compare=False)
    # Optional async prefetch before rechecking edited arguments (e.g. capability tags).
    prepare: Callable[[Mapping[str, Any]], Awaitable[None]] | None = field(
        default=None, compare=False
    )


@dataclass(frozen=True)
class Approve:
    # Also run this exact call again, for the rest of the session, without asking.
    for_session: bool = False


@dataclass(frozen=True)
class Edit:
    """Run the call with these arguments instead."""

    args: dict[str, Any]


@dataclass(frozen=True)
class Reject:
    # Told to the model, which gets it in place of the tool's result.
    reason: str = ""


type ReviewDecision = Approve | Edit | Reject


class Reviewer(Protocol):
    async def __call__(self, item: ReviewItem) -> ReviewDecision: ...


async def reject_all(item: ReviewItem) -> ReviewDecision:
    """For running without the UI: nobody is there to approve a call."""
    return Reject(
        "Nobody was available to approve it: the harness ran one prompt without its "
        "interactive UI."
    )
