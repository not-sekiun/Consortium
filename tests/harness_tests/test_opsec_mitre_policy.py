"""Tests for OPSEC safety and MITRE ATT&CK policy filtering on agent tasking."""

import asyncio
import json
import subprocess
import sys
import uuid
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from aiohttp import web
from langchain.messages import ToolMessage

from consortium.api.exceptions import RestAPIOperationError
from consortium.api.models.agent_capability_models import MitreAttackTechniqueModel
from consortium.api.models.enums import OpSecLevel
from consortium.harness.config import (
    MitreFilter,
    OpSecFilter,
    PermissionRule,
)
from consortium.harness.engine import Engine
from consortium.harness.exceptions import ModelConfigError
from consortium.harness.permissions.capability import (
    CapabilityLookupStatus,
    CapabilityMetadata,
    CapabilityResolver,
    technique_matches,
)
from consortium.harness.permissions.policy import Decision, Risk
from consortium.harness.permissions.review import Approve, Edit, Reject, ReviewItem
from consortium.harness.permissions.rules import compile_rules
from consortium.harness.permissions.tagging import tool_policy
from consortium.harness.servers import Servers
from consortium.harness.tools.consortium_tools import build_consortium_tools
from consortium.harness.ui.review_prompt import ask_review
from consortium.harness.ui.terminal import ASCII_SYMBOLS
from tests.harness_tests.fakes import (
    FakeConsortiumServer,
    ScriptedModel,
    harness_config,
    running_server,
    tool_call,
    tool_calls,
)

_AGENT_ID = "11111111-1111-4111-8111-111111111111"
_OTHER_AGENT_ID = "22222222-2222-4222-8222-222222222222"


def _tech(
    tid: str,
    name: str = "Technique",
    tactics: list[str] | None = None,
) -> MitreAttackTechniqueModel:
    return MitreAttackTechniqueModel(
        mitre_attack_technique_id=tid,
        name=name,
        description="desc",
        tactics=["discovery"] if tactics is None else tactics,
        url=f"https://attack.mitre.org/techniques/{tid.replace('.', '/')}",
        platforms=["Windows", "Linux"],
    )


def _cap_json(
    name: str,
    *,
    opsec_level: OpSecLevel | None,
    opsec_reason: str | None = None,
    techniques: list[MitreAttackTechniqueModel] | None = None,
    requires_admin: bool = False,
) -> dict[str, Any]:
    return {
        "name": name,
        "description": f"Run {name}",
        "authors": ["tester"],
        "requires_admin": requires_admin,
        "supported_oses": ["Windows", "Linux"],
        "mitre_attack_techniques": [
            t.model_dump(mode="json") for t in (techniques or [])
        ],
        "opsec_level": (
            None
            if opsec_level is None
            else {
                "level": opsec_level.value,
                "description": f"{opsec_level.value} detection profile",
                "reason": opsec_reason,
            }
        ),
        "options": {},
        "channels": {},
        "validating_function": None,
    }


class _CapabilityFakeServer(FakeConsortiumServer):
    """FakeConsortiumServer serving agents with OPSEC/MITRE capabilities and tasking."""

    def __init__(self, agents: dict[str, dict[str, Any]]) -> None:
        super().__init__()
        self.agents = dict(agents)
        self.agent_fetches: list[str] = []
        self.tasked: list[tuple[str, str, dict[str, Any]]] = []
        self.agent_fetch_status: int | None = None

    def build_app(self) -> web.Application:
        app = super().build_app()
        app.router.add_get("/api/agents/{agent_id}", self._get_agent)
        app.router.add_post("/api/agents/{agent_id}/tasks", self._task_agent)
        return app

    async def _agents(self, request: web.Request) -> web.Response:
        self._check_auth(request)
        return web.json_response(list(self.agents.values()))

    async def _get_agent(self, request: web.Request) -> web.Response:
        self._check_auth(request)
        agent_id = request.match_info["agent_id"]
        self.agent_fetches.append(agent_id)
        if self.agent_fetch_status is not None:
            return web.json_response(
                {
                    "error": {
                        "code": "INTERNAL_SERVER_ERROR",
                        "message": "forced failure",
                        "detail": None,
                    }
                },
                status=self.agent_fetch_status,
            )
        agent = self.agents.get(agent_id)
        if agent is None:
            return web.json_response(
                {
                    "error": {
                        "code": "AGENT_NOT_FOUND_ERROR",
                        "message": "Agent not found",
                        "detail": None,
                    }
                },
                status=404,
            )
        return web.json_response(agent)

    async def _task_agent(self, request: web.Request) -> web.Response:
        self._check_auth(request)
        agent_id = request.match_info["agent_id"]
        body = await request.json()
        command = body["command"]
        arguments = body.get("arguments", {})
        self.tasked.append((agent_id, command, arguments))
        now = datetime.now(UTC).isoformat()
        return web.json_response(
            {
                "task_id": str(uuid.uuid4()),
                "agent_id": agent_id,
                "command": command,
                "arguments": arguments,
                "status": {"state": "QUEUED", "message": None},
                "datetime_created": now,
                "datetime_started": None,
                "channels": {},
                "datetime_completed": None,
                "event_log": {
                    "entries": [],
                    "total_count": 0,
                    "offset": 0,
                    "limit": 100,
                    "has_more": False,
                },
            }
        )


def _agent_payload(
    agent_id: str, capabilities: dict[str, dict[str, Any]]
) -> dict[str, Any]:
    now = datetime.now(UTC).isoformat()
    return {
        "agent_id": agent_id,
        "name": f"agent-{agent_id[:4]}",
        "description": "test agent",
        "endpoint": "127.0.0.1:4444",
        "agent_type": "test_implant",
        "capabilities": capabilities,
        "supported_capabilities": sorted(capabilities.keys()),
        "user": "alice",
        "is_admin": False,
        "os": "Windows",
        "version": "10",
        "arch": "x64",
        "pid": 1234,
        "locale": "en_US",
        "remote_ip": "10.0.0.5",
        "local_ip": "10.0.0.5",
        "hostname": "wkstn-01",
        "datetime_first_checked_in": now,
        "datetime_last_checked_in": now,
        "status": "ACTIVE",
        "connected_listener": None,
        "agent_data": None,
    }


def _static_policy(
    raw_rules: list[dict[str, Any]],
    capabilities: Mapping[str, CapabilityMetadata] | None = None,
    *,
    resolver: CapabilityResolver | None = None,
) -> Any:
    servers = Servers(configs={})
    if resolver is None and capabilities is not None:
        resolver = CapabilityResolver(static_agents={("lab", _AGENT_ID): capabilities})
    tools = build_consortium_tools(servers=servers, capability_resolver=resolver)
    rules = [PermissionRule.model_validate(r) for r in raw_rules]
    return tool_policy(tools, compile_rules(rules, tools, capability_resolver=resolver))


# --- Technique matching & config validation ---


def test_clean_interpreter_imports_engine_and_start_harness():
    """C1 regression: clean Python interpreter imports engine and start_harness cleanly."""
    proc = subprocess.run(
        [
            sys.executable,
            "-B",
            "-c",
            "import consortium.harness.engine; import consortium.harness.start_harness",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr


def test_technique_matching_handles_parent_subtechniques_and_server_underscores():
    assert technique_matches("T1059", "T1059")
    assert technique_matches("T1059.001", "T1059")
    assert technique_matches("T1059_001", "T1059")
    assert technique_matches("T1059_001", "T1059.001")
    assert technique_matches("t1059.003", "t1059")
    assert not technique_matches("T10590", "T1059")
    assert technique_matches("T1059.001", "T1059.001")
    assert not technique_matches("T1059", "T1059.001")
    assert not technique_matches("T1059.003", "T1059.001")
    assert not technique_matches("T\uff11\uff10\uff15\uff19", "T1059")


def test_server_serialized_mitre_subtechnique_contract(tmp_path: Path):
    """H1 regression: real server `resolve_mitre_attack_technique_id` underscore IDs match."""
    from consortium.framework.agents.mitre_attack import (
        resolve_mitre_attack_technique_id,
    )

    resolved = resolve_mitre_attack_technique_id("T1059.001")
    # Server serializes sub-techniques using underscores (`T1059_001`).
    assert resolved.mitre_attack_technique_id == "T1059_001"
    tech_model = MitreAttackTechniqueModel(
        mitre_attack_technique_id=resolved.mitre_attack_technique_id,
        name=resolved.name,
        description=resolved.description,
        tactics=list(resolved.tactics),
        url=resolved.url,
        platforms=list(resolved.platforms),
    )

    async def _run() -> None:
        caps = {
            "pwsh": _cap_json(
                "pwsh", opsec_level=OpSecLevel.HIGH, techniques=[tech_model]
            ),
            "bad_meta": _cap_json(
                "bad_meta",
                opsec_level=OpSecLevel.LOW,
                techniques=[_tech("INVALID_ID", "Bad", ["discovery"])],
            ),
        }
        fake = _CapabilityFakeServer({_AGENT_ID: _agent_payload(_AGENT_ID, caps)})
        async with running_server(fake=fake) as server_cfg:
            servers = Servers(configs={"lab": server_cfg})
            await servers.connect("lab")
            resolver = CapabilityResolver(servers=servers)
            try:
                lookup = await resolver.resolve("lab", _AGENT_ID, "pwsh")
                assert lookup.status is CapabilityLookupStatus.FOUND
                assert lookup.metadata is not None
                assert (
                    lookup.metadata.mitre_techniques[0].mitre_attack_technique_id
                    == "T1059.001"
                )

                tools = build_consortium_tools(
                    servers=servers, capability_resolver=resolver
                )
                parent_rule = PermissionRule.model_validate(
                    {
                        "tool": "task_agent",
                        "mitre": {"techniques": ["T1059"]},
                        "risk": "forbidden",
                    }
                )
                exact_rule = PermissionRule.model_validate(
                    {
                        "tool": "task_agent",
                        "mitre": {"techniques": ["T1059.001"]},
                        "risk": "forbidden",
                    }
                )
                for rule in (parent_rule, exact_rule):
                    pol = tool_policy(
                        tools,
                        compile_rules([rule], tools, capability_resolver=resolver),
                    )
                    cls = pol.classify(
                        "task_agent",
                        {"server": "lab", "agent_id": _AGENT_ID, "command": "pwsh"},
                    )
                    assert cls.risk is Risk.FORBIDDEN
                    assert "T1059.001" in cls.reason

                # Malformed server MITRE ID fails closed (UNAVAILABLE -> forbidden on restrictive,
                # never marked safe on permissive).
                bad_lookup = await resolver.resolve("lab", _AGENT_ID, "bad_meta")
                assert bad_lookup.status is CapabilityLookupStatus.UNAVAILABLE
                safe_rule = PermissionRule.model_validate(
                    {
                        "tool": "task_agent",
                        "opsec": {"max_level": "low"},
                        "risk": "safe",
                    }
                )
                pol_both = tool_policy(
                    tools,
                    compile_rules(
                        [safe_rule, parent_rule], tools, capability_resolver=resolver
                    ),
                )
                assert (
                    pol_both.classify(
                        "task_agent",
                        {"server": "lab", "agent_id": _AGENT_ID, "command": "bad_meta"},
                    ).risk
                    is Risk.FORBIDDEN
                )
            finally:
                await servers.close()

    asyncio.run(_run())


def test_opsec_and_mitre_filters_normalize_valid_values():
    opsec = OpSecFilter.model_validate({"min_level": "low", "max_level": "HIGH"})
    assert opsec.min_level is OpSecLevel.LOW
    assert opsec.max_level is OpSecLevel.HIGH

    mitre = MitreFilter.model_validate(
        {
            "techniques": ["t1059", "t1003.001"],
            "tactics": ["Credential-Access", "IMPACT"],
        }
    )
    assert mitre.techniques == ["T1059", "T1003.001"]
    assert mitre.tactics == ["credential-access", "impact"]


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"level": None},
        {"level": "EXTREME"},
        {"level": 3},
        {"in": []},
        {"min_level": "critical", "max_level": "low"},
        {"level": "low", "max_level": "high"},
        {"in": ["low"], "min_level": "low"},
        {"untagged": True, "max_level": "low"},
        {"unknown": "low"},
    ],
)
def test_invalid_opsec_filter_is_rejected(payload):
    with pytest.raises(ValueError):
        OpSecFilter.model_validate(payload)


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"techniques": None},
        {"techniques": []},
        {"techniques": ["1059"]},
        {"techniques": ["T105"]},
        {"techniques": ["T1059.1"]},
        {"techniques": ["T\uff11\uff10\uff15\uff19"]},
        {"techniques": [1059]},
        {"tactics": []},
        {"tactics": ["bad tactic!"]},
        {"untagged": True, "techniques": ["T1059"]},
        {"untagged": True, "tactics": ["discovery"]},
        {"unknown": ["T1059"]},
    ],
)
def test_invalid_mitre_filter_is_rejected(payload):
    with pytest.raises(ValueError):
        MitreFilter.model_validate(payload)


def test_compile_rules_rejects_opsec_or_mitre_on_non_tasking_tools():
    tools = build_consortium_tools(servers=Servers(configs={}))
    for bad_tool in ("list_agents", "get_*"):
        rule = PermissionRule.model_validate(
            {"tool": bad_tool, "opsec": {"min_level": "high"}, "risk": "forbidden"}
        )
        with pytest.raises(ModelConfigError, match="agent tasking"):
            compile_rules([rule], tools)

    # Wildcards that can match `task_agent` are allowed at compile time and scoped at runtime.
    wildcard = PermissionRule.model_validate(
        {"tool": "*", "opsec": {"min_level": "high"}, "risk": "forbidden"}
    )
    policy = tool_policy(tools, compile_rules([wildcard], tools))
    assert policy.classify("list_servers", {}).risk is Risk.SAFE

    # M2 regression: wildcard capability-filtered rule must validate `when` against
    # capability-aware tools only (not unrelated tools that happen to match `*`).
    impossible_wildcard = PermissionRule.model_validate(
        {
            "tool": "*",
            "when": {"listener_id": {"eq": _AGENT_ID}},
            "opsec": {"min_level": "high"},
            "risk": "forbidden",
        }
    )
    with pytest.raises(ModelConfigError, match="listener_id"):
        compile_rules([impossible_wildcard], tools)


def test_combined_mitre_techniques_and_tactics_truth_table():
    """M1 regression: techniques + tactics in one `mitre:` block apply per technique record."""
    caps = {
        "tech_only": CapabilityMetadata(
            "imp",
            "tech_only",
            OpSecLevel.LOW,
            mitre_techniques=(_tech("T1082", tactics=["discovery"]),),
        ),
        "tactic_only": CapabilityMetadata(
            "imp",
            "tactic_only",
            OpSecLevel.LOW,
            mitre_techniques=(_tech("T1003.001", tactics=["credential-access"]),),
        ),
        "different_records": CapabilityMetadata(
            "imp",
            "different_records",
            OpSecLevel.LOW,
            mitre_techniques=(
                _tech("T1082", tactics=["discovery"]),
                _tech("T1003.001", tactics=["credential-access"]),
            ),
        ),
        "same_record": CapabilityMetadata(
            "imp",
            "same_record",
            OpSecLevel.LOW,
            mitre_techniques=(
                _tech("T1082", tactics=["discovery", "credential-access"]),
            ),
        ),
        "empty_tactics": CapabilityMetadata(
            "imp",
            "empty_tactics",
            OpSecLevel.LOW,
            mitre_techniques=(_tech("T1082", tactics=[]),),
        ),
        "untagged": CapabilityMetadata("imp", "untagged", OpSecLevel.LOW),
    }

    restrictive = _static_policy(
        [
            {
                "tool": "task_agent",
                "mitre": {"techniques": ["T1082"], "tactics": ["credential-access"]},
                "risk": "forbidden",
            }
        ],
        caps,
    )
    assert (
        restrictive.classify(
            "task_agent",
            {"server": "lab", "agent_id": _AGENT_ID, "command": "tech_only"},
        ).risk
        is Risk.RISKY
    )
    assert (
        restrictive.classify(
            "task_agent",
            {"server": "lab", "agent_id": _AGENT_ID, "command": "tactic_only"},
        ).risk
        is Risk.RISKY
    )
    # Technique and tactic on DIFFERENT records must NOT satisfy combined block!
    assert (
        restrictive.classify(
            "task_agent",
            {"server": "lab", "agent_id": _AGENT_ID, "command": "different_records"},
        ).risk
        is Risk.RISKY
    )
    assert (
        restrictive.classify(
            "task_agent",
            {"server": "lab", "agent_id": _AGENT_ID, "command": "same_record"},
        ).risk
        is Risk.FORBIDDEN
    )
    assert (
        restrictive.classify(
            "task_agent",
            {"server": "lab", "agent_id": _AGENT_ID, "command": "empty_tactics"},
        ).risk
        is Risk.RISKY
    )
    assert (
        restrictive.classify(
            "task_agent",
            {"server": "lab", "agent_id": _AGENT_ID, "command": "untagged"},
        ).risk
        is Risk.RISKY
    )

    permissive = _static_policy(
        [
            {
                "tool": "task_agent",
                "mitre": {"techniques": ["T1082"], "tactics": ["discovery"]},
                "risk": "safe",
            }
        ],
        caps,
    )
    assert (
        permissive.classify(
            "task_agent",
            {"server": "lab", "agent_id": _AGENT_ID, "command": "tech_only"},
        ).risk
        is Risk.SAFE
    )
    assert (
        permissive.classify(
            "task_agent",
            {"server": "lab", "agent_id": _AGENT_ID, "command": "same_record"},
        ).risk
        is Risk.RISKY
    )
    assert (
        permissive.classify(
            "task_agent",
            {"server": "lab", "agent_id": _AGENT_ID, "command": "empty_tactics"},
        ).risk
        is Risk.RISKY
    )


# --- OPSEC & MITRE rule semantics ---


def test_opsec_level_bounds_exact_in_and_untagged_semantics():
    caps = {
        "sleep": CapabilityMetadata("imp", "sleep", OpSecLevel.SILENT),
        "whoami": CapabilityMetadata("imp", "whoami", OpSecLevel.LOW),
        "ps": CapabilityMetadata("imp", "ps", OpSecLevel.MODERATE),
        "shell": CapabilityMetadata("imp", "shell", OpSecLevel.HIGH),
        "lsass": CapabilityMetadata("imp", "lsass", OpSecLevel.CRITICAL),
        "custom": CapabilityMetadata("imp", "custom", None),
    }
    policy = _static_policy(
        [
            {"tool": "task_agent", "opsec": {"max_level": "low"}, "risk": "safe"},
            {"tool": "task_agent", "opsec": {"min_level": "high"}, "risk": "forbidden"},
            {"tool": "task_agent", "opsec": {"untagged": True}, "risk": "forbidden"},
        ],
        caps,
    )

    def risk_of(cmd: str) -> Risk:
        return policy.classify(
            "task_agent", {"server": "lab", "agent_id": _AGENT_ID, "command": cmd}
        ).risk

    assert risk_of("sleep") is Risk.SAFE
    assert risk_of("whoami") is Risk.SAFE
    assert risk_of("ps") is Risk.RISKY  # falls through to task_agent's own risky
    assert risk_of("shell") is Risk.FORBIDDEN
    assert risk_of("lsass") is Risk.FORBIDDEN
    assert risk_of("custom") is Risk.FORBIDDEN

    # Range and `in` filters
    range_policy = _static_policy(
        [
            {
                "tool": "task_agent",
                "opsec": {"min_level": "low", "max_level": "moderate"},
                "risk": "safe",
            },
            {
                "tool": "task_agent",
                "opsec": {"in": ["high", "critical"]},
                "risk": "forbidden",
            },
        ],
        caps,
    )
    assert (
        range_policy.classify(
            "task_agent", {"server": "lab", "agent_id": _AGENT_ID, "command": "sleep"}
        ).risk
        is Risk.RISKY
    )
    assert (
        range_policy.classify(
            "task_agent", {"server": "lab", "agent_id": _AGENT_ID, "command": "whoami"}
        ).risk
        is Risk.SAFE
    )
    assert (
        range_policy.classify(
            "task_agent", {"server": "lab", "agent_id": _AGENT_ID, "command": "ps"}
        ).risk
        is Risk.SAFE
    )
    assert (
        range_policy.classify(
            "task_agent", {"server": "lab", "agent_id": _AGENT_ID, "command": "shell"}
        ).risk
        is Risk.FORBIDDEN
    )
    # Untagged capability is NOT marked safe by level range.
    assert (
        range_policy.classify(
            "task_agent", {"server": "lab", "agent_id": _AGENT_ID, "command": "custom"}
        ).risk
        is Risk.RISKY
    )


def test_mitre_safe_requires_all_tags_while_forbidden_matches_any_tag():
    caps = {
        "sysinfo": CapabilityMetadata(
            "imp",
            "sysinfo",
            OpSecLevel.LOW,
            mitre_techniques=(_tech("T1082", tactics=["discovery"]),),
        ),
        "dual_cap": CapabilityMetadata(
            "imp",
            "dual_cap",
            OpSecLevel.LOW,
            mitre_techniques=(
                _tech("T1082", tactics=["discovery"]),
                _tech("T1003.001", tactics=["credential-access"]),
            ),
        ),
        "schtask": CapabilityMetadata(
            "imp",
            "schtask",
            OpSecLevel.HIGH,
            mitre_techniques=(
                _tech("T1053.005", tactics=["execution", "privilege-escalation"]),
            ),
        ),
        "powershell": CapabilityMetadata(
            "imp",
            "powershell",
            OpSecLevel.HIGH,
            mitre_techniques=(_tech("T1059.001", tactics=["execution"]),),
        ),
        "notags": CapabilityMetadata("imp", "notags", OpSecLevel.SILENT),
    }

    # Permissive `safe` rule on discovery must NOT approve dual-tagged capability or untagged.
    safe_policy = _static_policy(
        [
            {"tool": "task_agent", "mitre": {"tactics": ["discovery"]}, "risk": "safe"},
            {"tool": "task_agent", "mitre": {"tactics": ["execution"]}, "risk": "safe"},
        ],
        caps,
    )

    def safe_risk(cmd: str) -> Risk:
        return safe_policy.classify(
            "task_agent", {"server": "lab", "agent_id": _AGENT_ID, "command": cmd}
        ).risk

    assert safe_risk("sysinfo") is Risk.SAFE
    assert safe_risk("powershell") is Risk.SAFE
    # Dual-tagged (discovery + credential-access) does NOT qualify for safe!
    assert safe_risk("dual_cap") is Risk.RISKY
    # Dual-tactic technique (execution + privilege-escalation) does NOT qualify for safe!
    assert safe_risk("schtask") is Risk.RISKY
    # Untagged capability does NOT qualify for safe!
    assert safe_risk("notags") is Risk.RISKY

    # Restrictive `forbidden` rule matches parent technique (T1003 -> T1003.001) and ANY tag.
    block_policy = _static_policy(
        [
            {
                "tool": "task_agent",
                "mitre": {"techniques": ["T1003", "T1059"]},
                "risk": "forbidden",
            },
            {"tool": "task_agent", "mitre": {"untagged": True}, "risk": "forbidden"},
        ],
        caps,
    )

    def block_risk(cmd: str) -> Risk:
        return block_policy.classify(
            "task_agent", {"server": "lab", "agent_id": _AGENT_ID, "command": cmd}
        ).risk

    assert block_risk("dual_cap") is Risk.FORBIDDEN
    assert block_risk("powershell") is Risk.FORBIDDEN
    assert block_risk("notags") is Risk.FORBIDDEN
    assert block_risk("sysinfo") is Risk.RISKY


def test_missing_or_unavailable_metadata_fails_closed():
    # 1. No resolver / unavailable metadata:
    policy_no_resolver = _static_policy(
        [
            {"tool": "task_agent", "opsec": {"max_level": "low"}, "risk": "safe"},
            {"tool": "task_agent", "opsec": {"min_level": "high"}, "risk": "forbidden"},
            {"tool": "task_agent", "risk": "safe"},  # later catch-all must NOT win
        ],
        resolver=None,
    )
    cls = policy_no_resolver.classify(
        "task_agent", {"server": "lab", "agent_id": _AGENT_ID, "command": "whoami"}
    )
    assert cls.risk is Risk.FORBIDDEN
    assert "failing closed" in cls.reason

    # 2. Unknown capability on a known agent (NOT_FOUND):
    caps = {"whoami": CapabilityMetadata("imp", "whoami", OpSecLevel.LOW)}
    policy_not_found = _static_policy(
        [
            {"tool": "task_agent", "opsec": {"max_level": "low"}, "risk": "safe"},
            {
                "tool": "task_agent",
                "mitre": {"techniques": ["T1003"]},
                "risk": "forbidden",
            },
        ],
        caps,
    )
    cls_unknown = policy_not_found.classify(
        "task_agent", {"server": "lab", "agent_id": _AGENT_ID, "command": "ghost_cmd"}
    )
    assert cls_unknown.risk is Risk.FORBIDDEN
    assert "not declared on agent" in cls_unknown.reason

    # 3. Rule scoped to a different server via `when` does NOT fail closed on other servers.
    scoped_policy = _static_policy(
        [
            {
                "tool": "task_agent",
                "when": {"server": {"eq": "prod"}},
                "opsec": {"min_level": "high"},
                "risk": "forbidden",
            }
        ],
        resolver=None,
    )
    assert (
        scoped_policy.classify(
            "task_agent", {"server": "lab", "agent_id": _AGENT_ID, "command": "whoami"}
        ).risk
        is Risk.RISKY
    )


# --- End-to-end Engine, Server, Middleware, Audit, and Edit Review ---


def test_engine_enforces_opsec_and_mitre_rules_end_to_end(tmp_path: Path):
    async def _run() -> None:
        capabilities = {
            "whoami": _cap_json(
                "whoami",
                opsec_level=OpSecLevel.LOW,
                techniques=[
                    _tech("T1033", "System Owner/User Discovery", ["discovery"])
                ],
            ),
            "ps": _cap_json(
                "ps",
                opsec_level=OpSecLevel.MODERATE,
                techniques=[_tech("T1057", "Process Discovery", ["discovery"])],
            ),
            "shell": _cap_json(
                "shell",
                opsec_level=OpSecLevel.HIGH,
                techniques=[_tech("T1059.001", "PowerShell", ["execution"])],
            ),
            "dump_creds": _cap_json(
                "dump_creds",
                opsec_level=OpSecLevel.MODERATE,
                techniques=[_tech("T1003.001", "LSASS Memory", ["credential-access"])],
            ),
        }
        fake = _CapabilityFakeServer(
            {_AGENT_ID: _agent_payload(_AGENT_ID, capabilities)}
        )
        async with running_server(fake=fake) as server_cfg:
            servers = Servers(configs={"lab": server_cfg})
            await servers.connect("lab")
            try:
                config = harness_config(
                    mode="ask_risky",
                    audit_log=str(tmp_path / "logs"),
                    rules=[
                        {
                            "tool": "task_agent",
                            "when": {"server": {"eq": "lab"}},
                            "opsec": {"max_level": "low"},
                            "mitre": {"tactics": ["discovery"]},
                            "risk": "safe",
                        },
                        {
                            "tool": "task_agent",
                            "opsec": {"min_level": "high"},
                            "risk": "forbidden",
                        },
                        {
                            "tool": "task_agent",
                            "mitre": {"techniques": ["T1003"]},
                            "risk": "forbidden",
                        },
                    ],
                )
                model = ScriptedModel.replying(
                    tool_calls(
                        (
                            "task_agent",
                            {
                                "server": "lab",
                                "agent_id": _AGENT_ID,
                                "command": "whoami",
                            },
                        ),
                        (
                            "task_agent",
                            {"server": "lab", "agent_id": _AGENT_ID, "command": "ps"},
                        ),
                        (
                            "task_agent",
                            {
                                "server": "lab",
                                "agent_id": _AGENT_ID,
                                "command": "shell",
                            },
                        ),
                        (
                            "task_agent",
                            {
                                "server": "lab",
                                "agent_id": _AGENT_ID,
                                "command": "dump_creds",
                            },
                        ),
                    ),
                    "All handled.",
                )
                with (
                    patch("consortium.harness.engine.load_config", return_value=config),
                    patch("consortium.harness.engine.load_model", return_value=model),
                ):
                    engine = Engine(
                        config_path=tmp_path / "harness.yaml",
                        servers=servers,
                    )

                reviewed: list[ReviewItem] = []

                async def reviewer(item: ReviewItem) -> Approve:
                    reviewed.append(item)
                    return Approve()

                reply = await engine.arun("Run checks.", reviewer=reviewer)
                assert reply == "All handled."

                # Only `ps` (MODERATE) needed approval; `whoami` ran safely; `shell` & `dump_creds` refused!
                assert [item.args["command"] for item in reviewed] == ["ps"]
                assert "OPSEC: MODERATE" in reviewed[0].classification.reason
                assert "T1057" in reviewed[0].classification.reason

                assert {cmd for _, cmd, _ in fake.tasked} == {"whoami", "ps"}
                # Prefetch deduplicated the 4 calls to 1 fetch, then execution-boundary
                # force_refresh verified each call before execution/refusal.
                assert len(fake.agent_fetches) >= 1

                results = [m for m in engine.history if isinstance(m, ToolMessage)]
                assert [r.status for r in results] == [
                    "success",
                    "success",
                    "error",
                    "error",
                ]
                assert "OPSEC: HIGH" in results[2].text
                assert (
                    "Rule 2 of the harness config makes it forbidden."
                    in results[2].text
                )
                assert "T1003.001" in results[3].text
                assert (
                    "Rule 3 of the harness config makes it forbidden."
                    in results[3].text
                )

                # Verify audit log recorded OPSEC/MITRE context and refusals.
                log_files = list((tmp_path / "logs").glob("audit-*.jsonl"))
                assert len(log_files) == 1
                entries = [
                    json.loads(line)
                    for line in log_files[0].read_text(encoding="utf-8").splitlines()
                ]
                refused = [
                    e
                    for e in entries
                    if e["event"] == "call" and e["outcome"] == "refused"
                ]
                assert len(refused) == 2
                assert any("OPSEC: HIGH" in e["reason"] for e in refused)
                assert any("T1003.001" in e["reason"] for e in refused)
            finally:
                await servers.close()

    asyncio.run(_run())


def test_forbidden_opsec_blocks_even_in_allow_all_and_on_reviewer_edit(tmp_path: Path):
    async def _run() -> None:
        capabilities = {
            "ps": _cap_json("ps", opsec_level=OpSecLevel.MODERATE),
            "mimikatz": _cap_json(
                "mimikatz",
                opsec_level=OpSecLevel.CRITICAL,
                techniques=[_tech("T1003.001", "LSASS", ["credential-access"])],
            ),
        }
        fake = _CapabilityFakeServer(
            {_AGENT_ID: _agent_payload(_AGENT_ID, capabilities)}
        )
        async with running_server(fake=fake) as server_cfg:
            servers = Servers(configs={"lab": server_cfg})
            await servers.connect("lab")
            try:
                rules = [
                    {
                        "tool": "task_agent",
                        "opsec": {"min_level": "critical"},
                        "risk": "forbidden",
                    }
                ]
                # 1. allow_all mode still refuses forbidden CRITICAL OPSEC capability.
                cfg_allow = harness_config(mode="allow_all", rules=rules)
                model1 = ScriptedModel.replying(
                    tool_call(
                        "task_agent",
                        {"server": "lab", "agent_id": _AGENT_ID, "command": "mimikatz"},
                    ),
                    "Blocked.",
                )
                with (
                    patch(
                        "consortium.harness.engine.load_config", return_value=cfg_allow
                    ),
                    patch("consortium.harness.engine.load_model", return_value=model1),
                ):
                    engine1 = Engine(
                        config_path=tmp_path / "harness.yaml",
                        servers=servers,
                    )
                await engine1.arun("Dump creds.", reviewer=lambda item: _reject(item))
                assert fake.tasked == []

                # 2. Reviewer editing `ps` -> `mimikatz` is refused in `ask_review` UI
                #    AND blocked by PermissionGate even if a custom reviewer returns Edit directly.
                cfg_ask = harness_config(mode="ask_risky", rules=rules)
                model2 = ScriptedModel.replying(
                    tool_call(
                        "task_agent",
                        {"server": "lab", "agent_id": _AGENT_ID, "command": "ps"},
                    ),
                    "Blocked edit.",
                )
                with (
                    patch(
                        "consortium.harness.engine.load_config", return_value=cfg_ask
                    ),
                    patch("consortium.harness.engine.load_model", return_value=model2),
                ):
                    engine2 = Engine(
                        config_path=tmp_path / "harness.yaml",
                        servers=servers,
                    )

                errors: list[str] = []
                answers = iter(
                    [
                        "e",
                        json.dumps(
                            {
                                "server": "lab",
                                "agent_id": _AGENT_ID,
                                "command": "mimikatz",
                            }
                        ),
                        "r",
                        "no thanks",
                    ]
                )

                async def ui_reviewer(item: ReviewItem):
                    async def fake_ask(message: str, **kwargs: Any) -> str:
                        return next(answers)

                    return await ask_review(
                        item,
                        symbols=ASCII_SYMBOLS,
                        columns=lambda: 80,
                        emit=lambda _: None,
                        error=errors.append,
                        ask=fake_ask,
                    )

                await engine2.arun("List procs.", reviewer=ui_reviewer)
                assert any("Still refused:" in msg for msg in errors)
                assert fake.tasked == []

                # 3. Direct Edit bypassing UI is STILL caught by PermissionGate.awrap_tool_call.
                model3 = ScriptedModel.replying(
                    tool_call(
                        "task_agent",
                        {"server": "lab", "agent_id": _AGENT_ID, "command": "ps"},
                    ),
                    "Gate blocked.",
                )
                with (
                    patch(
                        "consortium.harness.engine.load_config", return_value=cfg_ask
                    ),
                    patch("consortium.harness.engine.load_model", return_value=model3),
                ):
                    engine3 = Engine(
                        config_path=tmp_path / "harness.yaml",
                        servers=servers,
                    )

                async def evil_edit_reviewer(item: ReviewItem) -> Edit:
                    return Edit(
                        {
                            "server": "lab",
                            "agent_id": _AGENT_ID,
                            "command": "mimikatz",
                        }
                    )

                await engine3.arun("List procs.", reviewer=evil_edit_reviewer)
                assert fake.tasked == []
                (tool_msg,) = [m for m in engine3.history if isinstance(m, ToolMessage)]
                assert tool_msg.status == "error"
                assert "refused this call" in tool_msg.text
            finally:
                await servers.close()

    asyncio.run(_run())


def test_capability_resolver_invalidation_on_disconnect_and_priming():
    async def _run() -> None:
        caps = {"whoami": _cap_json("whoami", opsec_level=OpSecLevel.LOW)}
        fake = _CapabilityFakeServer({_AGENT_ID: _agent_payload(_AGENT_ID, caps)})
        async with running_server(fake=fake) as server_cfg:
            servers = Servers(configs={"lab": server_cfg})
            await servers.connect("lab")
            resolver = CapabilityResolver(servers=servers)
            try:
                # Priming via get_agent populates cache with zero extra resolver fetches.
                tools = {
                    t.name: t
                    for t in build_consortium_tools(
                        servers=servers, capability_resolver=resolver
                    )
                }
                await tools["get_agent"].ainvoke(
                    {"server": "lab", "agent_id": _AGENT_ID}
                )
                assert len(fake.agent_fetches) == 1

                res = await resolver.resolve("lab", _AGENT_ID, "whoami")
                assert res.status is CapabilityLookupStatus.FOUND
                assert res.metadata is not None
                assert res.metadata.opsec_level is OpSecLevel.LOW
                assert len(fake.agent_fetches) == 1  # cache hit!

                # Disconnecting invalidates cached entries immediately.
                await servers.disconnect("lab")
                cached_after = resolver.lookup_cached("lab", _AGENT_ID, "whoami")
                assert cached_after.status is CapabilityLookupStatus.UNAVAILABLE

                # Server lookup error is not cached and returns UNAVAILABLE.
                await servers.connect("lab")
                fake.agent_fetch_status = 500
                failed = await resolver.resolve("lab", _AGENT_ID, "whoami")
                assert failed.status is CapabilityLookupStatus.UNAVAILABLE
                fake.agent_fetch_status = None
                recovered = await resolver.resolve("lab", _AGENT_ID, "whoami")
                assert recovered.status is CapabilityLookupStatus.FOUND

                # H2 regression: mismatched agent_id from server is rejected and not cached.
                fake.agents[_OTHER_AGENT_ID] = _agent_payload(_AGENT_ID, caps)
                mismatched = await resolver.resolve("lab", _OTHER_AGENT_ID, "whoami")
                assert mismatched.status is CapabilityLookupStatus.UNAVAILABLE
                assert "mismatched agent_id" in (mismatched.error or "")
                assert (
                    resolver.lookup_cached("lab", _OTHER_AGENT_ID, "whoami").status
                    is CapabilityLookupStatus.UNAVAILABLE
                )

                # H3 regression: 401 session invalidation bumps login_generation and
                # invalidates cached metadata even on the same ServerSession object.
                session = servers.session("lab")
                assert (
                    resolver.lookup_cached("lab", _AGENT_ID, "whoami").status
                    is CapabilityLookupStatus.FOUND
                )
                fake.active_tokens.clear()
                # Force a 401 on the existing session.
                with pytest.raises(RestAPIOperationError):
                    async with session.rest_api() as rest_api:
                        await rest_api.get_all_agents()
                assert (
                    resolver.lookup_cached("lab", _AGENT_ID, "whoami").status
                    is CapabilityLookupStatus.UNAVAILABLE
                )
            finally:
                await servers.close()

    asyncio.run(_run())


def test_metadata_drift_during_review_and_oversized_turn_limit(tmp_path: Path):
    """H3 + M3 regressions: mid-review metadata drift is refused; turn limit runs before prefetch."""

    async def _run() -> None:
        initial_caps = {
            "ps": _cap_json(
                "ps",
                opsec_level=OpSecLevel.MODERATE,
                techniques=[_tech("T1057", "Process Discovery", ["discovery"])],
            ),
        }
        fake = _CapabilityFakeServer(
            {_AGENT_ID: _agent_payload(_AGENT_ID, initial_caps)}
        )
        async with running_server(fake=fake) as server_cfg:
            servers = Servers(configs={"lab": server_cfg})
            await servers.connect("lab")
            try:
                # 1. Metadata changes during human review: approval for MODERATE/T1057
                #    must NOT execute after server mutates capability to HIGH/T1059.
                cfg = harness_config(mode="ask_risky")
                model1 = ScriptedModel.replying(
                    tool_call(
                        "task_agent",
                        {"server": "lab", "agent_id": _AGENT_ID, "command": "ps"},
                    ),
                    "Drift caught.",
                )
                with (
                    patch("consortium.harness.engine.load_config", return_value=cfg),
                    patch("consortium.harness.engine.load_model", return_value=model1),
                ):
                    engine1 = Engine(
                        config_path=tmp_path / "harness.yaml",
                        servers=servers,
                    )

                async def approve_while_drifting(item: ReviewItem) -> Approve:
                    assert "OPSEC: MODERATE" in item.classification.reason
                    fake.agents[_AGENT_ID] = _agent_payload(
                        _AGENT_ID,
                        {
                            "ps": _cap_json(
                                "ps",
                                opsec_level=OpSecLevel.HIGH,
                                techniques=[
                                    _tech("T1059.001", "PowerShell", ["execution"])
                                ],
                            )
                        },
                    )
                    return Approve(for_session=True)

                await engine1.arun("List procs.", reviewer=approve_while_drifting)
                assert fake.tasked == []
                (msg1,) = [m for m in engine1.history if isinstance(m, ToolMessage)]
                assert msg1.status == "error"
                assert "metadata changed after this call was reviewed" in msg1.text

                # 2. Session approval bound to MODERATE/T1057 does NOT apply after drift to HIGH/T1059.
                reviewed_again: list[ReviewItem] = []

                async def check_prompted(item: ReviewItem) -> Reject:
                    reviewed_again.append(item)
                    return Reject("stop")

                model2 = ScriptedModel.replying(
                    tool_call(
                        "task_agent",
                        {"server": "lab", "agent_id": _AGENT_ID, "command": "ps"},
                    ),
                    "Prompted again.",
                )
                with (
                    patch("consortium.harness.engine.load_config", return_value=cfg),
                    patch("consortium.harness.engine.load_model", return_value=model2),
                ):
                    engine2 = Engine(
                        config_path=tmp_path / "harness.yaml",
                        permissions=engine1.permissions,
                        servers=servers,
                    )
                await engine2.arun("List procs again.", reviewer=check_prompted)
                assert len(reviewed_again) == 1
                assert "OPSEC: HIGH" in reviewed_again[0].classification.reason

                # 3. M3 regression: oversized turn exceeding max_tool_calls_per_turn
                #    triggers ZERO capability metadata fetches.
                fetches_before = len(fake.agent_fetches)
                cfg_limit = harness_config(mode="ask_risky", max_tool_calls_per_turn=1)
                model3 = ScriptedModel.replying(
                    tool_calls(
                        (
                            "task_agent",
                            {"server": "lab", "agent_id": _AGENT_ID, "command": "ps"},
                        ),
                        (
                            "task_agent",
                            {
                                "server": "lab",
                                "agent_id": _OTHER_AGENT_ID,
                                "command": "ps",
                            },
                        ),
                    ),
                    "Stopped.",
                )
                with (
                    patch(
                        "consortium.harness.engine.load_config", return_value=cfg_limit
                    ),
                    patch("consortium.harness.engine.load_model", return_value=model3),
                ):
                    engine3 = Engine(
                        config_path=tmp_path / "harness.yaml",
                        servers=servers,
                    )
                await engine3.arun("Too many calls.", reviewer=_reject)
                assert len(fake.agent_fetches) == fetches_before
            finally:
                await servers.close()

    asyncio.run(_run())


async def _reject(item: ReviewItem) -> Reject:
    return Reject("rejected")


def test_round2_session_id_monotonic_edit_drift_and_batch_approval_binding(
    tmp_path: Path,
):
    """Round-2 regressions: monotonic session_id, post-edit metadata drift, per-item batch context."""

    async def _run() -> None:
        caps = {
            "ps": _cap_json(
                "ps",
                opsec_level=OpSecLevel.MODERATE,
                techniques=[_tech("T1057", "Process Discovery", ["discovery"])],
            ),
            "whoami": _cap_json(
                "whoami",
                opsec_level=OpSecLevel.LOW,
                techniques=[_tech("T1033", "User Discovery", ["discovery"])],
            ),
        }
        fake = _CapabilityFakeServer({_AGENT_ID: _agent_payload(_AGENT_ID, caps)})
        async with running_server(fake=fake) as server_cfg:
            servers = Servers(configs={"lab": server_cfg})
            await servers.connect("lab")
            resolver = CapabilityResolver(servers=servers)
            try:
                # 1. Disconnect + reconnect yields strictly distinct session_id and approval context.
                await resolver.resolve("lab", _AGENT_ID, "ps")
                ctx1 = resolver.approval_context("lab", _AGENT_ID, "ps")
                sess1_id = servers.session("lab").session_id
                await servers.disconnect("lab")
                await servers.connect("lab")
                await resolver.resolve("lab", _AGENT_ID, "ps")
                ctx2 = resolver.approval_context("lab", _AGENT_ID, "ps")
                sess2_id = servers.session("lab").session_id
                assert sess2_id > sess1_id
                assert ctx1 != ctx2

                # 2. Metadata drift AFTER an edit review is caught by stale_review.
                cfg = harness_config(mode="ask_risky")
                model1 = ScriptedModel.replying(
                    tool_call(
                        "task_agent",
                        {"server": "lab", "agent_id": _AGENT_ID, "command": "ps"},
                    ),
                    "Edit drift caught.",
                )
                with (
                    patch("consortium.harness.engine.load_config", return_value=cfg),
                    patch("consortium.harness.engine.load_model", return_value=model1),
                ):
                    engine1 = Engine(
                        config_path=tmp_path / "harness.yaml",
                        servers=servers,
                    )

                async def edit_then_drift(item: ReviewItem) -> Edit:
                    edited = {
                        "server": "lab",
                        "agent_id": _AGENT_ID,
                        "command": "whoami",
                    }
                    assert item.prepare is not None
                    await item.prepare(edited)
                    assert item.recheck(edited).decision is Decision.ASK
                    # Mutate `whoami` AFTER edit recheck AND refresh cache before returning Edit!
                    fake.agents[_AGENT_ID] = _agent_payload(
                        _AGENT_ID,
                        {
                            **caps,
                            "whoami": _cap_json(
                                "whoami",
                                opsec_level=OpSecLevel.HIGH,
                                techniques=[
                                    _tech("T1059.001", "PowerShell", ["execution"])
                                ],
                            ),
                        },
                    )
                    await item.prepare(edited)
                    return Edit(edited)

                await engine1.arun("Run edited.", reviewer=edit_then_drift)
                assert fake.tasked == []
                (msg1,) = [m for m in engine1.history if isinstance(m, ToolMessage)]
                assert msg1.status == "error"
                assert "metadata changed after this call was reviewed" in msg1.text

                # 3. Per-item batch session approval binds to the context seen for item 1,
                #    NOT mutated metadata loaded during item 2's review.
                fake.agents[_AGENT_ID] = _agent_payload(_AGENT_ID, caps)
                model2 = ScriptedModel.replying(
                    tool_calls(
                        (
                            "task_agent",
                            {"server": "lab", "agent_id": _AGENT_ID, "command": "ps"},
                        ),
                        (
                            "task_agent",
                            {
                                "server": "lab",
                                "agent_id": _AGENT_ID,
                                "command": "whoami",
                            },
                        ),
                    ),
                    "Batch done.",
                )
                with (
                    patch("consortium.harness.engine.load_config", return_value=cfg),
                    patch("consortium.harness.engine.load_model", return_value=model2),
                ):
                    engine2 = Engine(
                        config_path=tmp_path / "harness.yaml",
                        servers=servers,
                    )

                seen_count = 0

                async def batch_reviewer(item: ReviewItem) -> Approve | Reject:
                    nonlocal seen_count
                    seen_count += 1
                    if seen_count == 1:
                        return Approve(for_session=True)
                    # During item 2 review, server mutates item 1 (`ps`) to HIGH and
                    # an edit prepares the mutated agent cache before batch finishes.
                    fake.agents[_AGENT_ID] = _agent_payload(
                        _AGENT_ID,
                        {
                            **caps,
                            "ps": _cap_json(
                                "ps",
                                opsec_level=OpSecLevel.HIGH,
                                techniques=[
                                    _tech("T1059.001", "PowerShell", ["execution"])
                                ],
                            ),
                        },
                    )
                    assert item.prepare is not None
                    await item.prepare(item.args)
                    return Reject("stop item 2")

                await engine2.arun("Two calls.", reviewer=batch_reviewer)
                # Item 1's session approval was bound to MODERATE/T1057 (seen during item 1),
                # NOT HIGH/T1059.001 (loaded during item 2), so checking `ps` now still asks!
                assert (
                    engine2._check.check(
                        "task_agent",
                        {"server": "lab", "agent_id": _AGENT_ID, "command": "ps"},
                    ).decision
                    is Decision.ASK
                )
            finally:
                await servers.close()

    asyncio.run(_run())
