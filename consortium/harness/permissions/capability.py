"""Agent capability OPSEC and MITRE ATT&CK metadata lookup for the policy engine.

Resolves and caches `AgentCapabilityModel` metadata (`opsec_level`,
`mitre_attack_techniques`, `requires_admin`) from connected Consortium servers so
permission rules and approval prompts can filter and display agent tasking risk.
"""

import asyncio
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

_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_DEFAULT_TTL_SECONDS = 300.0
_DEFAULT_FETCH_TIMEOUT_SECONDS = 5.0
_MAX_CACHED_AGENTS = 512


def technique_matches(technique_id: str, pattern: str) -> bool:
    """Return True if `technique_id` matches MITRE ATT&CK `pattern`.

    A parent technique pattern such as ``T1059`` matches both ``T1059`` and any of its
    sub-techniques (``T1059.001``, ``T1059.003``, ...). A sub-technique pattern such as
    ``T1059.001`` matches only that exact sub-technique.
    """
    tid = technique_id.strip().upper()
    pat = pattern.strip().upper()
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
    ) -> CapabilityMetadata:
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
            mitre_techniques=tuple(capability.mitre_attack_techniques),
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


@dataclass(frozen=True)
class CapabilityLookup:
    """Outcome of looking up capability metadata for one agent tasking call."""

    status: CapabilityLookupStatus
    metadata: CapabilityMetadata | None = None
    error: str | None = None


@dataclass
class _CachedAgent:
    session_ref: weakref.ReferenceType[ServerSession]
    expires_at: float
    capabilities: dict[str, CapabilityMetadata]


class CapabilityResolver:
    """Resolves and caches agent capability metadata from Consortium servers.

    Cache entries are tied to the active `ServerSession` object via a weak reference so
    disconnecting or reconnecting a server invalidates cached capabilities immediately.
    Transient lookup failures are never cached.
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
        self._static_agents: dict[tuple[str, str], dict[str, CapabilityMetadata]] = (
            {key: dict(capabilities) for key, capabilities in static_agents.items()}
            if static_agents is not None
            else {}
        )
        self._ttl_seconds = ttl_seconds
        self._fetch_timeout_seconds = fetch_timeout_seconds
        self._clock = clock
        self._lock = threading.Lock()
        self._cache: dict[tuple[str, str], _CachedAgent] = {}

    def prime_from_agent(self, server: str, agent: AgentModel) -> None:
        """Warm the cache from an `AgentModel` already fetched from `server`."""
        if self._servers is None:
            return
        try:
            session = self._servers.session(name=server)
        except ServerNotConnectedError:
            return
        if session.closed:
            return
        self._store(
            server=server, agent_id=agent.agent_id, session=session, agent=agent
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

    async def resolve(
        self, server: str, agent_id: str, command: str
    ) -> CapabilityLookup:
        """Return capability metadata, fetching from `server` if not cached."""
        if not _is_canonical_uuid(agent_id):
            return CapabilityLookup(
                CapabilityLookupStatus.UNAVAILABLE,
                error="'agent_id' is not a valid UUID",
            )
        cached = self.lookup_cached(server, agent_id, command)
        if cached.status is not CapabilityLookupStatus.UNAVAILABLE:
            return cached
        if self._servers is None:
            return cached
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
        try:
            async with asyncio.timeout(self._fetch_timeout_seconds):
                async with session.rest_api() as rest_api:
                    agent = await rest_api.get_agent_by_agent_id(agent_id=agent_id)
        except TimeoutError:
            return CapabilityLookup(
                CapabilityLookupStatus.UNAVAILABLE,
                error=f"timed out fetching agent '{agent_id}' from server {server!r}",
            )
        except RestAPIOperationError as exc:
            return CapabilityLookup(
                CapabilityLookupStatus.UNAVAILABLE,
                error=f"server {server!r} returned HTTP {exc.status_code} ({exc.code})",
            )
        except (ConsortiumAPIError, HarnessError) as exc:
            return CapabilityLookup(
                CapabilityLookupStatus.UNAVAILABLE,
                error=str(exc),
            )
        if session.closed:
            return CapabilityLookup(
                CapabilityLookupStatus.UNAVAILABLE,
                error=f"server {server!r} disconnected during lookup",
            )
        capabilities = self._store(
            server=server, agent_id=agent_id, session=session, agent=agent
        )
        return _lookup_in_map(capabilities, command)

    def _store(
        self,
        *,
        server: str,
        agent_id: str,
        session: ServerSession,
        agent: AgentModel,
    ) -> dict[str, CapabilityMetadata]:
        capabilities = {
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
            or now >= entry.expires_at
        ]
        for key in stale:
            self._cache.pop(key, None)
        while len(self._cache) >= _MAX_CACHED_AGENTS:
            oldest_key = next(iter(self._cache))
            self._cache.pop(oldest_key, None)


def _lookup_in_map(
    capabilities: Mapping[str, CapabilityMetadata], command: str
) -> CapabilityLookup:
    metadata = capabilities.get(command)
    if metadata is None:
        return CapabilityLookup(
            CapabilityLookupStatus.NOT_FOUND,
            error=f"capability {command!r} is not declared on this agent",
        )
    return CapabilityLookup(CapabilityLookupStatus.FOUND, metadata=metadata)


def _is_canonical_uuid(value: Any) -> bool:
    return isinstance(value, str) and bool(_UUID_RE.fullmatch(value))
