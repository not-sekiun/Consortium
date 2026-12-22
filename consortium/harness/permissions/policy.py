"""Decide whether a tool call runs, waits for a person's approval, or is refused.

Two questions are kept apart. A tool says how risky one call is, from its arguments
(`Risk`). The operator says how much they want to be asked (`Mode`). `decide()`
combines the two through a fixed table, and only the bypass flag
(`--dangerously-skip-permissions`) lets a forbidden call run.
"""

import json
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from consortium.api.models.enums import OpSecLevel

OPSEC_ORDER: dict[OpSecLevel, int] = {
    OpSecLevel.SILENT: 0,
    OpSecLevel.LOW: 1,
    OpSecLevel.MODERATE: 2,
    OpSecLevel.HIGH: 3,
    OpSecLevel.CRITICAL: 4,
}


def opsec_rank(level: OpSecLevel) -> int:
    """Return the numeric severity rank of an `OpSecLevel` (SILENT=0 .. CRITICAL=4)."""
    return OPSEC_ORDER[level]


class Risk(StrEnum):
    SAFE = "safe"
    RISKY = "risky"
    FORBIDDEN = "forbidden"


class Mode(StrEnum):
    """How much the operator wants to be asked before a call runs."""

    ALLOW_ALL = "allow_all"
    ASK_RISKY = "ask_risky"
    ASK_ALL = "ask_all"

    @property
    def description(self) -> str:
        return _MODE_DESCRIPTIONS[self]


_MODE_DESCRIPTIONS = {
    Mode.ALLOW_ALL: "run safe and risky calls without asking",
    Mode.ASK_RISKY: "ask before risky calls",
    Mode.ASK_ALL: "ask before every call",
}


class Decision(StrEnum):
    ALLOW = "allow"
    ASK = "ask"
    DENY = "deny"


@dataclass(frozen=True)
class Classification:
    """How risky one call is, and why, in words a person reviewing it can read."""

    risk: Risk
    reason: str


# Takes a call's arguments. It should be pure: the same arguments, the same answer.
Classifier = Callable[[Mapping[str, Any]], Classification]

_TABLE: dict[Mode, dict[Risk, Decision]] = {
    Mode.ALLOW_ALL: {Risk.SAFE: Decision.ALLOW, Risk.RISKY: Decision.ALLOW},
    Mode.ASK_RISKY: {Risk.SAFE: Decision.ALLOW, Risk.RISKY: Decision.ASK},
    Mode.ASK_ALL: {Risk.SAFE: Decision.ASK, Risk.RISKY: Decision.ASK},
}


def decide(risk: Risk, mode: Mode, *, bypass: bool = False) -> Decision:
    """The decision for a call of this risk: no mode lets a forbidden call run."""
    if bypass:
        return Decision.ALLOW
    if risk is Risk.FORBIDDEN:
        return Decision.DENY
    return _TABLE[mode][risk]


# Takes a tool's name and a call's arguments; `None` when the rule does not apply.
Rule = Callable[[str, Mapping[str, Any]], Classification | None]


class ToolPolicy:
    """How risky each tool's calls are, from the classifiers the tools carry and the
    operator's rules.

    Built once, when the tools load; classifying a call is then a lookup and a few
    function calls. The operator's rules come first, and the first that applies
    decides, except that no rule can let through a call its tool forbids. It fails
    closed: a tool without a classifier, or a classifier or rule that raises or
    returns something else, makes the call risky (or forbidden, if a later rule
    forbids it).
    """

    def __init__(
        self, classifiers: Mapping[str, Classifier], rules: Sequence[Rule] = ()
    ) -> None:
        self._classifiers = dict(classifiers)
        self._rules = tuple(rules)

    def classify(self, tool: str, args: Mapping[str, Any]) -> Classification:
        own = self._own_classification(tool, args)
        if own.risk is Risk.FORBIDDEN:
            return own
        failed = False
        for rule in self._rules:
            try:
                result = rule(tool, args)
            except Exception:  # noqa: BLE001 - fail closed on any rule bug
                failed = True
                continue
            if result is None:
                continue
            if not isinstance(result, Classification):
                failed = True
                continue
            # Once a rule has failed, the call is risky unless a later rule forbids it.
            if not failed or result.risk is Risk.FORBIDDEN:
                # What the tool says of the call stays: it can name what the arguments
                # do not show, such as the address behind a server's name.
                return Classification(result.risk, f"{own.reason} {result.reason}")
        return _unclassifiable(tool) if failed else own

    def _own_classification(self, tool: str, args: Mapping[str, Any]) -> Classification:
        classifier = self._classifiers.get(tool)
        if classifier is None:
            return Classification(
                Risk.RISKY, f"'{tool}' has no risk rules, so it counts as risky."
            )
        try:
            result = classifier(args)
        except Exception:  # noqa: BLE001 - fail closed on any classifier bug
            result = None
        if not isinstance(result, Classification):
            return _unclassifiable(tool)
        return result


def _unclassifiable(tool: str) -> Classification:
    return Classification(
        Risk.RISKY,
        f"The call to '{tool}' could not be classified, so it counts as risky.",
    )


@dataclass(frozen=True)
class Verdict:
    classification: Classification
    decision: Decision
    # Allowed because the operator approved this exact call earlier in the session.
    approved_for_session: bool = False


class Permissions:
    """The operator's choices for this harness session.

    The mode can change while the harness runs; the bypass flag is fixed when the
    harness starts, and only the command line sets it. Calls the operator approved for
    the session run again without asking, unless they are forbidden.
    """

    def __init__(self, mode: Mode = Mode.ASK_RISKY, *, bypass: bool = False) -> None:
        self._lock = threading.Lock()
        self._mode = mode
        self._bypass = bypass
        self._approved: set[tuple[str, str, str]] = set()

    @property
    def mode(self) -> Mode:
        with self._lock:
            return self._mode

    @mode.setter
    def mode(self, mode: Mode) -> None:
        with self._lock:
            self._mode = mode

    @property
    def bypass(self) -> bool:
        return self._bypass

    def approve_for_session(
        self, tool: str, args: Mapping[str, Any], *, context_key: str = ""
    ) -> None:
        with self._lock:
            self._approved.add((tool, args_key(args), context_key))

    def verdict(
        self,
        tool: str,
        args: Mapping[str, Any],
        classification: Classification,
        *,
        context_key: str = "",
    ) -> Verdict:
        with self._lock:
            mode = self._mode
            approved = (tool, args_key(args), context_key) in self._approved
        if approved and classification.risk is not Risk.FORBIDDEN:
            return Verdict(classification, Decision.ALLOW, approved_for_session=True)
        return Verdict(
            classification, decide(classification.risk, mode, bypass=self._bypass)
        )


def args_key(args: Mapping[str, Any]) -> str:
    return json.dumps(args, sort_keys=True, default=str)
