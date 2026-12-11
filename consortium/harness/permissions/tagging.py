"""Let a tool carry its own risk rules, in code, next to its definition.

@risk(Risk.SAFE)
@tool
def list_files(directory: str) -> str: ...

@risk(classify_command)  # decides from each call's arguments
@tool
def run_shell(command: str) -> str: ...
"""

from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any

from langchain.tools import BaseTool

from consortium.harness.permissions.policy import (
    Classification,
    Classifier,
    Risk,
    Rule,
    ToolPolicy,
)

# The tag is kept in the tool's own metadata, so it travels with the tool.
RISK_METADATA_KEY = "consortium.harness.risk"


def risk[T: BaseTool](rule: Risk | Classifier) -> Callable[[T], T]:
    """Tag a tool: every call has this risk, or the classifier decides per call."""

    def tag(tool: T) -> T:
        classifier = _fixed(tool.name, rule) if isinstance(rule, Risk) else rule
        tool.metadata = {**(tool.metadata or {}), RISK_METADATA_KEY: classifier}
        return tool

    return tag


def tool_policy(tools: Iterable[BaseTool], rules: Sequence[Rule] = ()) -> ToolPolicy:
    """Compile the tags of these tools, and the operator's rules, into a policy.

    Untagged tools count as risky unless a rule says otherwise.
    """
    classifiers: dict[str, Classifier] = {}
    for tool in tools:
        classifier = (tool.metadata or {}).get(RISK_METADATA_KEY)
        if classifier is not None:
            classifiers[tool.name] = classifier
    return ToolPolicy(classifiers, rules)


def _fixed(name: str, level: Risk) -> Classifier:
    classification = Classification(level, f"'{name}' is tagged {level}.")

    def classify(args: Mapping[str, Any]) -> Classification:
        return classification

    return classify
