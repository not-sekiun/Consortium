"""The operator's permission rules, from the `permissions:` block of the harness config.

Each rule names a tool, or a pattern of tool names, and can test the call's arguments;
the first rule that matches a call sets its risk. They are checked against the loaded
tools when the harness starts, so a misspelt tool or argument is reported then instead
of silently never matching.
"""

import posixpath
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from fnmatch import fnmatchcase
from pathlib import PurePosixPath
from typing import Any

from langchain.tools import BaseTool

from consortium.harness.config import ArgumentMatch, PermissionRule
from consortium.harness.exceptions import ModelConfigError
from consortium.harness.permissions.policy import Classification, Risk, Rule

# A value holding one of these could chain a second command after the one a rule
# expects, as in `git status; rm -rf ~`. A rule that marks calls safe never matches
# such a value, so the call falls through to the tool's own classifier. PowerShell runs
# what is in parentheses even without a `$` before them.
_SHELL_CONTROL = re.compile(r"[;&|<>`(\r\n]")

# A Windows drive such as `C:`, kept apart while `..` segments are collapsed.
_DRIVE = re.compile(r"[A-Za-z]:")

_MISSING = object()

type _Test = Callable[[Any], bool]


def compile_rules(
    rules: Sequence[PermissionRule], tools: Iterable[BaseTool]
) -> list[Rule]:
    """Check the rules against the tools and make them ready to match calls."""
    arguments = {tool.name: dict(tool.args) for tool in tools}
    return [
        _compile(number, rule, arguments) for number, rule in enumerate(rules, start=1)
    ]


def _compile(
    number: int, rule: PermissionRule, arguments: dict[str, dict[str, Any]]
) -> Rule:
    where = f"permissions.rules[{number}] (tool '{rule.tool}')"
    is_pattern = any(character in rule.tool for character in "*?[")
    tools = [name for name in arguments if fnmatchcase(name, rule.tool)]
    # A pattern may match no tool yet: the tools a server provides can change.
    if not tools and not is_pattern:
        raise ModelConfigError(
            f"{where}: there is no tool named '{rule.tool}'. The tools are: "
            + ", ".join(sorted(arguments))
            + "."
        )
    for argument in rule.when:
        if tools and not any(argument in arguments[name] for name in tools):
            raise ModelConfigError(
                f"{where}: no matching tool has an argument '{argument}'."
            )
    if tools and not any(rule.when.keys() <= arguments[name].keys() for name in tools):
        raise ModelConfigError(
            f"{where}: no matching tool has all of the arguments "
            + ", ".join(f"'{argument}'" for argument in rule.when)
            + "."
        )

    marks_safe = rule.risk is Risk.SAFE
    tests = [
        (argument, _test(match, marks_safe)) for argument, match in rule.when.items()
    ]
    # The model may leave out an argument that has a default; the tool then runs
    # with the default, so the rule tests that.
    defaults = {
        name: {
            argument: schema["default"]
            for argument, schema in arguments[name].items()
            if isinstance(schema, Mapping) and "default" in schema
        }
        for name in tools
    }
    reason = f"Rule {number} of the harness config makes it {rule.risk}."

    def classify(tool: str, args: Mapping[str, Any]) -> Classification | None:
        if not fnmatchcase(tool, rule.tool):
            return None
        for argument, test in tests:
            # The tool never sees an argument it does not have, whatever the model sent.
            if argument not in arguments.get(tool, {}):
                return None
            value = args.get(argument, defaults.get(tool, {}).get(argument, _MISSING))
            if value is _MISSING:
                return None
            if marks_safe and isinstance(value, str) and _SHELL_CONTROL.search(value):
                return None
            if not test(value):
                return None
        return Classification(rule.risk, reason)

    return classify


def _test(match: ArgumentMatch, marks_safe: bool) -> _Test:
    # The config allows exactly one field per match.
    if "eq" in match.model_fields_set:
        expected = match.eq
        return lambda value: _same(value, expected)
    if match.in_ is not None:
        options = match.in_
        return lambda value: any(_same(value, option) for option in options)
    if match.prefix is not None:
        prefix = match.prefix
        return lambda value: isinstance(value, str) and value.startswith(prefix)
    if match.regex is not None:
        pattern = re.compile(match.regex)
        return lambda value: isinstance(value, str) and bool(pattern.search(value))
    globs = [match.glob] if isinstance(match.glob, str) else list(match.glob or [])
    globs = [glob.replace("\\", "/") for glob in globs]
    # A rule that marks paths safe matches their case exactly, so `notes/**` does not
    # also cover `NOTES/`; one that tightens matches any case, as `**/*.pem` should
    # catch `KEY.PEM` on a file system that ignores case.
    return lambda value: (
        isinstance(value, str)
        and _path_matches(value, globs, case_sensitive=marks_safe)
    )


def _same(value: Any, expected: Any) -> bool:
    # `True == 1` in Python; a rule for `1` should not match `true`.
    return type(value) is type(expected) and value == expected


def _path_matches(value: str, globs: list[str], *, case_sensitive: bool) -> bool:
    if not value:
        return False
    path = PurePosixPath(_normalise(value))
    for glob in globs:
        if path.full_match(glob, case_sensitive=case_sensitive):
            return True
        # `**/` needs a name before its slash, so `**/*.pem` misses `/key.pem`.
        if (
            glob.startswith("**/")
            and path.is_absolute()
            and path.full_match("/" + glob, case_sensitive=case_sensitive)
        ):
            return True
    return False


def _normalise(value: str) -> str:
    """Forward slashes, with `.` and `..` collapsed so `notes/../.env` is `.env`."""
    value = value.replace("\\", "/")
    drive = ""
    if _DRIVE.match(value):
        drive, value = value[:2], value[2:]
    return drive + posixpath.normpath(value) if value else drive
