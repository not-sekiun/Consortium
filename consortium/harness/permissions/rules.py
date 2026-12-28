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

from consortium.harness.config import (
    ArgumentMatch,
    MitreFilter,
    OpSecFilter,
    PermissionRule,
)
from consortium.harness.exceptions import ModelConfigError
from consortium.harness.permissions.capability import (
    CAPABILITY_METADATA_TOOLS,
    CapabilityLookup,
    CapabilityLookupStatus,
    CapabilityMetadata,
    CapabilityResolver,
    technique_matches,
)
from consortium.harness.permissions.policy import (
    Classification,
    Risk,
    Rule,
    opsec_rank,
)

# A value holding one of these could chain a second command after the one a rule
# expects, as in `git status; rm -rf ~`. A rule that marks calls safe never matches
# such a value, so the call falls through to the tool's own classifier. PowerShell runs
# what is in parentheses even without a `$` before them, and a script block given to a
# method without them, as in `$pid.ForEach{calc}`.
_SHELL_CONTROL = re.compile(r"[;&|<>`($\{\r\n]")

# A Windows drive such as `C:`, kept apart while `..` segments are collapsed.
_DRIVE = re.compile(r"[A-Za-z]:")

_MISSING = sentinel("_MISSING")

type _Test = Callable[[Any], bool]


def compile_rules(
    rules: Sequence[PermissionRule],
    tools: Iterable[BaseTool],
    *,
    capability_resolver: CapabilityResolver | None = None,
) -> list[Rule]:
    """Check the rules against the tools and make them ready to match calls."""
    arguments = {tool.name: dict(tool.args) for tool in tools}
    return [
        _compile(number, rule, arguments, capability_resolver=capability_resolver)
        for number, rule in enumerate(rules, start=1)
    ]


def _compile(
    number: int,
    rule: PermissionRule,
    arguments: dict[str, dict[str, Any]],
    *,
    capability_resolver: CapabilityResolver | None = None,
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
    has_capability_filter = rule.opsec is not None or rule.mitre is not None
    effective_tools = tools
    if has_capability_filter:
        if not any(fnmatchcase(name, rule.tool) for name in CAPABILITY_METADATA_TOOLS):
            raise ModelConfigError(
                f"{where}: 'opsec' and 'mitre' filters only apply to agent tasking "
                f"tools ({', '.join(sorted(CAPABILITY_METADATA_TOOLS))})."
            )
        if tools:
            effective_tools = [
                name for name in tools if name in CAPABILITY_METADATA_TOOLS
            ]
            if not effective_tools:
                raise ModelConfigError(
                    f"{where}: 'opsec' and 'mitre' filters only apply to agent tasking "
                    f"tools ({', '.join(sorted(CAPABILITY_METADATA_TOOLS))})."
                )
    for argument in rule.when:
        if effective_tools and not any(
            argument in arguments[name] for name in effective_tools
        ):
            raise ModelConfigError(
                f"{where}: no matching tool has an argument '{argument}'."
            )
    if effective_tools and not any(
        rule.when.keys() <= arguments[name].keys() for name in effective_tools
    ):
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
        for name in effective_tools
    }
    reason = f"Rule {number} of the harness config makes it {rule.risk}."

    def classify(tool: str, args: Mapping[str, Any]) -> Classification | None:
        if not fnmatchcase(tool, rule.tool):
            return None
        if has_capability_filter and tool not in CAPABILITY_METADATA_TOOLS:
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
        if has_capability_filter:
            return _classify_capability_filter(
                args=args,
                opsec=rule.opsec,
                mitre=rule.mitre,
                risk=rule.risk,
                reason=reason,
                marks_safe=marks_safe,
                capability_resolver=capability_resolver,
            )
        return Classification(rule.risk, reason)

    return classify


def _classify_capability_filter(
    *,
    args: Mapping[str, Any],
    opsec: OpSecFilter | None,
    mitre: MitreFilter | None,
    risk: Risk,
    reason: str,
    marks_safe: bool,
    capability_resolver: CapabilityResolver | None,
) -> Classification | None:
    server = args.get("server")
    agent_id = args.get("agent_id")
    command = args.get("command")
    if (
        not isinstance(server, str)
        or not server
        or not isinstance(agent_id, str)
        or not isinstance(command, str)
        or not command.strip()
    ):
        return None

    lookup = (
        capability_resolver.lookup_cached(server, agent_id, command)
        if capability_resolver is not None
        else CapabilityLookup(
            CapabilityLookupStatus.UNAVAILABLE,
            error="no capability metadata resolver is configured",
        )
    )
    if lookup.status is not CapabilityLookupStatus.FOUND or lookup.metadata is None:
        # Fail closed: never weaken to `safe` when capability metadata cannot be
        # verified, and enforce tightening (`risky`/`forbidden`) rules conservatively.
        if marks_safe:
            return None
        if lookup.status is CapabilityLookupStatus.NOT_FOUND:
            return Classification(
                risk,
                f"Capability {command!r} is not declared on agent '{agent_id}'; "
                f"cannot verify OPSEC/MITRE policy. {reason}",
            )
        detail = f" ({lookup.error})" if lookup.error else ""
        return Classification(
            risk,
            f"Could not verify capability metadata for {command!r} on agent "
            f"'{agent_id}'{detail}; failing closed for OPSEC/MITRE policy. {reason}",
        )

    metadata = lookup.metadata
    if opsec is not None and not _matches_opsec(opsec, metadata):
        return None
    if mitre is not None and not _matches_mitre(mitre, metadata, marks_safe=marks_safe):
        return None
    return Classification(risk, reason)


def _matches_opsec(flt: OpSecFilter, metadata: CapabilityMetadata) -> bool:
    level = metadata.opsec_level
    if flt.untagged is True:
        return level is None
    if flt.untagged is False and level is None:
        return False
    if level is None:
        return False
    if flt.level is not None:
        return level is flt.level
    if flt.in_ is not None:
        return level in flt.in_
    if flt.min_level is not None and opsec_rank(level) < opsec_rank(flt.min_level):
        return False
    if flt.max_level is not None and opsec_rank(level) > opsec_rank(flt.max_level):
        return False
    return True


def _matches_mitre(
    flt: MitreFilter, metadata: CapabilityMetadata, *, marks_safe: bool
) -> bool:
    techniques = metadata.mitre_techniques
    if flt.untagged is True:
        return len(techniques) == 0
    if flt.untagged is False and not techniques:
        return False
    if flt.techniques is None and flt.tactics is None:
        return True
    if not techniques:
        return False

    allowed_tactics = None if flt.tactics is None else set(flt.tactics)

    def _tech_matches_safe(tech: Any) -> bool:
        if flt.techniques is not None and not any(
            technique_matches(tech.mitre_attack_technique_id, pattern)
            for pattern in flt.techniques
        ):
            return False
        if allowed_tactics is not None and not (
            bool(tech.tactics)
            and all(
                tactic.strip().lower() in allowed_tactics for tactic in tech.tactics
            )
        ):
            return False
        return True

    def _tech_matches_restrictive(tech: Any) -> bool:
        if flt.techniques is not None and not any(
            technique_matches(tech.mitre_attack_technique_id, pattern)
            for pattern in flt.techniques
        ):
            return False
        if allowed_tactics is not None and not any(
            tactic.strip().lower() in allowed_tactics for tactic in tech.tactics
        ):
            return False
        return True

    if marks_safe:
        # Permissive rules require every tagged technique record on the capability
        # to satisfy all configured predicates so dual-tagged capabilities cannot
        # slip through.
        return all(_tech_matches_safe(tech) for tech in techniques)
    # Restrictive rules trigger if any single technique record satisfies all
    # configured predicates in this `mitre:` block.
    return any(_tech_matches_restrictive(tech) for tech in techniques)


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
