"""Agent capability OPSEC and MITRE ATT&CK metadata lookup for the policy engine.

Resolves and caches `AgentCapabilityModel` metadata (`opsec_level`,
`mitre_attack_techniques`, `requires_admin`) from connected Consortium servers so
permission rules and approval prompts can filter and display agent tasking risk.
"""

import asyncio
import json
import re
import threading
import time
import weakref
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from consortium.api.exceptions import ConsortiumAPIError, RestAPIOperationError
from consortium.api.models.agent_models import AgentModel
from consortium.api.models.c2_type_models import (
    AgentCapabilityModel,
    MitreAttackTechniqueModel,
)
from consortium.api.models.enums import OpSecLevel
from consortium.harness.exceptions import HarnessError, ServerNotConnectedError
from consortium.harness.servers import Servers
from consortium.harness.session import ServerSession

CAPABILITY_METADATA_TOOLS: frozenset[str] = frozenset({"task_agent"})

_UUID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.ASCII
)
# Consortium's server serializes MITRE sub-techniques with underscores (`T1059_001`)
# while YAML config and ATT&CK notation use dots (`T1059.001`). Canonicalize both to
# dotted ASCII uppercase (`T1059.001`) at the boundary.
_MITRE_ID_RE = re.compile(r"^T[0-9]{4}(?:[._][0-9]{3})?$", re.ASCII | re.IGNORECASE)
_DEFAULT_TTL_SECONDS = 300.0
_DEFAULT_FETCH_TIMEOUT_SECONDS = 5.0
_MAX_CACHED_AGENTS = 512


def canonicalize_mitre_technique_id(raw_id: str) -> str | None:
    """Normalize a MITRE ATT&CK technique ID to canonical dotted ASCII uppercase.

    Accepts both dotted (``T1059.001``) and server-serialized underscore
    (``T1059_001``) sub-technique IDs, returning ``T1059.001``. Returns ``None`` if
    `raw_id` does not match a valid ASCII ATT&CK technique identifier.
    """
    if not isinstance(raw_id, str):
        return None
    cleaned = raw_id.strip().upper()
    if not _MITRE_ID_RE.fullmatch(cleaned):
        return None
    return cleaned.replace("_", ".")


def technique_matches(technique_id: str, pattern: str) -> bool:
    """Return True if `technique_id` matches MITRE ATT&CK `pattern`.

    A parent technique pattern such as ``T1059`` matches both ``T1059`` and any of its
    sub-techniques (``T1059.001``, ``T1059_001``, ``T1059.003``, ...). A sub-technique
    pattern such as ``T1059.001`` matches only that exact sub-technique.
    """
    tid = canonicalize_mitre_technique_id(technique_id)
    pat = canonicalize_mitre_technique_id(pattern)
    if tid is None or pat is None:
        return False
    if "." in pat:
        return tid == pat
    return tid == pat or tid.startswith(f"{pat}.")


class CapabilityLookupStatus(StrEnum):
    FOUND = "found"
    NOT_FOUND = "not_found"
    UNAVAILABLE = "unavailable"


@dataclass(frozen=True)
class CapabilityMetadata:
    """OPSEC safety and MITRE ATT&CK metadata for one declared agent capability."""

    agent_type: str
    command: str
    opsec_level: OpSecLevel | None
    opsec_reason: str | None = None
    mitre_techniques: tuple[MitreAttackTechniqueModel, ...] = ()
    requires_admin: bool = False

    @classmethod
    def from_model(
        cls, *, agent_type: str, command: str, capability: AgentCapabilityModel
    ) -> CapabilityMetadata | None:
        """Convert an API capability model, canonicalizing MITRE IDs.

        Returns ``None`` if any MITRE ATT&CK technique identifier is malformed so
        policy evaluation fails closed instead of silently ignoring unrecognized tags.
        """
        canonical_techniques: list[MitreAttackTechniqueModel] = []
        for tech in capability.mitre_attack_techniques:
            canonical_id = canonicalize_mitre_technique_id(
                tech.mitre_attack_technique_id
            )
            if canonical_id is None:
                return None
            if canonical_id != tech.mitre_attack_technique_id:
                tech = tech.model_copy(
                    update={"mitre_attack_technique_id": canonical_id}
                )
            canonical_techniques.append(tech)
        return cls(
            agent_type=agent_type,
            command=command,
            opsec_level=(
                None if capability.opsec_level is None else capability.opsec_level.level
            ),
            opsec_reason=(
                None
                if capability.opsec_level is None
                else capability.opsec_level.reason
            ),
            mitre_techniques=tuple(canonical_techniques),
            requires_admin=capability.requires_admin,
        )

    def format_summary(self) -> str:
        """Concise human-readable OPSEC and MITRE summary for review prompts and logs."""
        opsec = (
            f"OPSEC: {self.opsec_level.value}"
            if self.opsec_level is not None
            else "OPSEC: untagged"
        )
        if not self.mitre_techniques:
            return opsec
        ids = ", ".join(t.mitre_attack_technique_id for t in self.mitre_techniques)
        return f"{opsec}; MITRE: {ids}"

    def fingerprint(self) -> str:
        """Stable digest of policy-relevant metadata for session-approval binding."""
        return json.dumps(
            {
                "agent_type": self.agent_type,
                "command": self.command,
                "opsec_level": (
                    None if self.opsec_level is None else self.opsec_level.value
                ),
                "mitre": sorted(
                    (
                        t.mitre_attack_technique_id,
                        sorted(tactic.strip().lower() for tactic in t.tactics),
                    )
                    for t in self.mitre_techniques
                ),
                "requires_admin": self.requires_admin,
            },
            sort_keys=True,
        )


@dataclass(frozen=True)
class CapabilityLookup:
    """Outcome of looking up capability metadata for one agent tasking call."""

    status: CapabilityLookupStatus
    metadata: CapabilityMetadata | None = None
    error: str | None = None


@dataclass
class _CachedAgent:
    session_ref: weakref.ReferenceType[ServerSession]
    login_generation: int
    expires_at: float
    # `None` value for a command means the server declared it with malformed metadata.
    capabilities: dict[str, CapabilityMetadata | None]


class CapabilityResolver:
    """Resolves and caches agent capability metadata from Consortium servers.

    Cache entries are tied to the active `ServerSession` object and its
    `login_generation` so disconnecting, reconnecting, or discarding a stale `401`
    login invalidates cached capabilities immediately. Transient lookup failures and
    mismatched agent identities are never cached.
    """

    def __init__(
        self,
        servers: Servers | None = None,
        *,
        static_agents: Mapping[tuple[str, str], Mapping[str, CapabilityMetadata]]
        | None = None,
        ttl_seconds: float = _DEFAULT_TTL_SECONDS,
        fetch_timeout_seconds: float = _DEFAULT_FETCH_TIMEOUT_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._servers = servers
        self._static_agents: dict[
            tuple[str, str], dict[str, CapabilityMetadata | None]
        ] = (
            {
                key: {
                    cmd: _normalize_static_metadata(meta) for cmd, meta in caps.items()
                }
                for key, caps in static_agents.items()
            }
            if static_agents is not None
            else {}
        )
        self._ttl_seconds = ttl_seconds
        self._fetch_timeout_seconds = fetch_timeout_seconds
        self._clock = clock
        self._lock = threading.Lock()
        self._cache: dict[tuple[str, str], _CachedAgent] = {}

    def prime_from_agent(
        self,
        server: str,
        agent: AgentModel,
        *,
        expected_agent_id: str | None = None,
    ) -> None:
        """Warm the cache from an `AgentModel` already fetched from `server`."""
        if self._servers is None:
            return
        if not _is_canonical_uuid(agent.agent_id):
            return
        if expected_agent_id is not None and agent.agent_id != expected_agent_id:
            return
        try:
            session = self._servers.session(name=server)
        except ServerNotConnectedError:
            return
        if session.closed:
            return
        self._store(
            server=server,
            agent_id=agent.agent_id,
            session=session,
            login_generation=session.login_generation,
            agent=agent,
        )

    def lookup_cached(
        self, server: str, agent_id: str, command: str
    ) -> CapabilityLookup:
        """Synchronously inspect cached or static capability metadata (no network I/O)."""
        key = (server, agent_id)
        if key in self._static_agents:
            return _lookup_in_map(self._static_agents[key], command)
        if self._servers is None:
            return CapabilityLookup(
                CapabilityLookupStatus.UNAVAILABLE,
                error="no server registry is configured",
            )
        try:
            session = self._servers.session(name=server)
        except ServerNotConnectedError:
            return CapabilityLookup(
                CapabilityLookupStatus.UNAVAILABLE,
                error=f"server {server!r} is not connected",
            )
        if session.closed:
            return CapabilityLookup(
                CapabilityLookupStatus.UNAVAILABLE,
                error=f"server {server!r} is disconnected",
            )
        now = self._clock()
        with self._lock:
            entry = self._cache.get(key)
            if (
                entry is None
                or entry.session_ref() is not session
                or entry.login_generation != session.login_generation
                or now >= entry.expires_at
            ):
                if entry is not None:
                    self._cache.pop(key, None)
                return CapabilityLookup(
                    CapabilityLookupStatus.UNAVAILABLE,
                    error="capability metadata has not been loaded",
                )
            capabilities = entry.capabilities
        return _lookup_in_map(capabilities, command)

    def approval_context(self, server: str, agent_id: str, command: str) -> str:
        """Return a session-approval context key bound to connection + capability metadata."""
        lookup = self.lookup_cached(server, agent_id, command)
        session_tag = "static"
        if self._servers is not None:
            try:
                session = self._servers.session(name=server)
            except ServerNotConnectedError:
                session_tag = "disconnected"
            else:
                session_tag = f"sess:{session.session_id}:{session.login_generation}"
        if (
            lookup.status is CapabilityLookupStatus.FOUND
            and lookup.metadata is not None
        ):
            return f"{session_tag}:{lookup.metadata.fingerprint()}"
        return f"{session_tag}:{lookup.status.value}"

    async def resolve(
        self,
        server: str,
        agent_id: str,
        command: str,
        *,
        force_refresh: bool = False,
    ) -> CapabilityLookup:
        """Return capability metadata, fetching from `server` when needed.

        When `force_refresh` is True (used at the execution enforcement boundary and
        after reviewer edits), bypasses any cached entry and evicts stale data if the
        fresh lookup fails so enforcement always fails closed.
        """
        if not _is_canonical_uuid(agent_id):
            return CapabilityLookup(
                CapabilityLookupStatus.UNAVAILABLE,
                error="'agent_id' is not a valid UUID",
            )
        key = (server, agent_id)
        if key in self._static_agents:
            return _lookup_in_map(self._static_agents[key], command)
        if not force_refresh:
            cached = self.lookup_cached(server, agent_id, command)
            if cached.status is not CapabilityLookupStatus.UNAVAILABLE:
                return cached
        if self._servers is None:
            return CapabilityLookup(
                CapabilityLookupStatus.UNAVAILABLE,
                error="no server registry is configured",
            )
        try:
            session = self._servers.session(name=server)
        except ServerNotConnectedError:
            self._invalidate(key)
            return CapabilityLookup(
                CapabilityLookupStatus.UNAVAILABLE,
                error=f"server {server!r} is not connected",
            )
        if session.closed:
            self._invalidate(key)
            return CapabilityLookup(
                CapabilityLookupStatus.UNAVAILABLE,
                error=f"server {server!r} is disconnected",
            )
        try:
            async with asyncio.timeout(self._fetch_timeout_seconds):
                async with session.rest_api() as rest_api:
                    agent = await rest_api.get_agent_by_agent_id(agent_id=agent_id)
                    login_generation = session.login_generation
        except TimeoutError:
            if force_refresh:
                self._invalidate(key)
            return CapabilityLookup(
                CapabilityLookupStatus.UNAVAILABLE,
                error=f"timed out fetching agent '{agent_id}' from server {server!r}",
            )
        except RestAPIOperationError as exc:
            if force_refresh:
                self._invalidate(key)
            return CapabilityLookup(
                CapabilityLookupStatus.UNAVAILABLE,
                error=f"server {server!r} returned HTTP {exc.status_code} ({exc.code})",
            )
        except (ConsortiumAPIError, HarnessError) as exc:
            if force_refresh:
                self._invalidate(key)
            return CapabilityLookup(
                CapabilityLookupStatus.UNAVAILABLE,
                error=str(exc),
            )
        if session.closed:
            self._invalidate(key)
            return CapabilityLookup(
                CapabilityLookupStatus.UNAVAILABLE,
                error=f"server {server!r} disconnected during lookup",
            )
        if agent.agent_id != agent_id:
            if force_refresh:
                self._invalidate(key)
            return CapabilityLookup(
                CapabilityLookupStatus.UNAVAILABLE,
                error=f"server {server!r} returned metadata for a mismatched agent_id",
            )
        capabilities = self._store(
            server=server,
            agent_id=agent_id,
            session=session,
            login_generation=login_generation,
            agent=agent,
        )
        return _lookup_in_map(capabilities, command)

    def _invalidate(self, key: tuple[str, str]) -> None:
        with self._lock:
            self._cache.pop(key, None)

    def _store(
        self,
        *,
        server: str,
        agent_id: str,
        session: ServerSession,
        login_generation: int,
        agent: AgentModel,
    ) -> dict[str, CapabilityMetadata | None]:
        capabilities: dict[str, CapabilityMetadata | None] = {
            name: CapabilityMetadata.from_model(
                agent_type=agent.agent_type.name,
                command=name,
                capability=capability,
            )
            for name, capability in agent.agent_type.agent_capabilities.items()
        }
        now = self._clock()
        entry = _CachedAgent(
            session_ref=weakref.ref(session),
            login_generation=login_generation,
            expires_at=now + self._ttl_seconds,
            capabilities=capabilities,
        )
        with self._lock:
            self._evict_locked(now)
            self._cache[(server, agent_id)] = entry
        return capabilities

    def _evict_locked(self, now: float) -> None:
        stale = [
            key
            for key, entry in self._cache.items()
            if (sess := entry.session_ref()) is None
            or sess.closed
            or entry.login_generation != sess.login_generation
            or now >= entry.expires_at
        ]
        for key in stale:
            self._cache.pop(key, None)
        while len(self._cache) >= _MAX_CACHED_AGENTS:
            oldest_key = next(iter(self._cache))
            self._cache.pop(oldest_key, None)


def _normalize_static_metadata(
    meta: CapabilityMetadata,
) -> CapabilityMetadata | None:
    canonical_techniques: list[MitreAttackTechniqueModel] = []
    for tech in meta.mitre_techniques:
        canonical_id = canonicalize_mitre_technique_id(tech.mitre_attack_technique_id)
        if canonical_id is None:
            return None
        if canonical_id != tech.mitre_attack_technique_id:
            tech = tech.model_copy(update={"mitre_attack_technique_id": canonical_id})
        canonical_techniques.append(tech)
    if tuple(canonical_techniques) == meta.mitre_techniques:
        return meta
    return CapabilityMetadata(
        agent_type=meta.agent_type,
        command=meta.command,
        opsec_level=meta.opsec_level,
        opsec_reason=meta.opsec_reason,
        mitre_techniques=tuple(canonical_techniques),
        requires_admin=meta.requires_admin,
    )


def _lookup_in_map(
    capabilities: Mapping[str, CapabilityMetadata | None], command: str
) -> CapabilityLookup:
    if command not in capabilities:
        return CapabilityLookup(
            CapabilityLookupStatus.NOT_FOUND,
            error=f"capability {command!r} is not declared on this agent",
        )
    metadata = capabilities[command]
    if metadata is None:
        return CapabilityLookup(
            CapabilityLookupStatus.UNAVAILABLE,
            error=f"capability {command!r} has unrecognized MITRE ATT&CK technique metadata",
        )
    return CapabilityLookup(CapabilityLookupStatus.FOUND, metadata=metadata)


def _is_canonical_uuid(value: Any) -> bool:
    return isinstance(value, str) and bool(_UUID_RE.fullmatch(value))
