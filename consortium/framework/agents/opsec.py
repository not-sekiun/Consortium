from typing import ClassVar

from pydantic import JsonValue

from consortium.api.models.enums import OpSecLevel

_OPSEC_LEVEL_DESCRIPTIONS: dict[OpSecLevel, str] = {
    OpSecLevel.SILENT: (
        "Pure implant-internal actions with no new host or network telemetry "
        "beyond normal beaconing. Examples: changing sleep or jitter, or "
        "reading data already in memory."
    ),
    OpSecLevel.LOW: (
        "In-process native API calls that look like ordinary application "
        "behavior. Examples: directory listing, current user info, process "
        "listing."
    ),
    OpSecLevel.MODERATE: (
        "Common but monitored surfaces. These are detectable by a tuned SOC "
        "but rarely alert by default. Examples: registry reads, LDAP queries, "
        "share enumeration, screenshots, file writes to user directories."
    ),
    OpSecLevel.HIGH: (
        "Behavior that most EDRs log or flag. Examples: spawning child "
        "processes, injection or fork-and-run, scheduled tasks, remote "
        "authentication to other hosts."
    ),
    OpSecLevel.CRITICAL: (
        "High-fidelity detections that often alert immediately. Examples: "
        "LSASS access, remote service creation, disabling security tooling, "
        "writing binaries to remote hosts, mass scanning."
    ),
}


class OpSec:
    """Declarative OPSEC safety classification for an agent capability.

    Use the predefined tier attributes (`OpSec.SILENT`, `OpSec.LOW`,
    `OpSec.MODERATE`, `OpSec.HIGH`, `OpSec.CRITICAL`) directly when the default
    tier description is sufficient, or call one with a `reason` describing why
    the capability carries that detection footprint:

    ```python
    opsec_level = OpSec.SILENT
    opsec_level = OpSec.HIGH(reason="Spawns a child shell process.")
    ```

    Attributes:
        level: The detection footprint tier (`OpSecLevel`).
        description: Default static description explaining what this tier means.
        reason: Optional author-provided prose explaining why the capability has
            this OPSEC level.
    """

    __slots__ = ("_level", "_description", "_reason")

    SILENT: ClassVar[OpSec]
    LOW: ClassVar[OpSec]
    MODERATE: ClassVar[OpSec]
    HIGH: ClassVar[OpSec]
    CRITICAL: ClassVar[OpSec]

    def __init__(
        self,
        level: OpSecLevel,
        reason: str | None = None,
    ) -> None:
        if not isinstance(level, OpSecLevel):
            raise TypeError(
                f"`level` must be an `OpSecLevel`, got `{type(level).__name__}`."
            )
        if reason is not None and not isinstance(reason, str):
            raise TypeError(
                f"`reason` must be a `str` or `None`, got `{type(reason).__name__}`."
            )
        self._level = level
        self._description = _OPSEC_LEVEL_DESCRIPTIONS[level]
        self._reason = reason

    @property
    def level(self) -> OpSecLevel:
        """The detection footprint tier."""
        return self._level

    @property
    def description(self) -> str:
        """Default static description explaining what this tier means."""
        return self._description

    @property
    def reason(self) -> str | None:
        """Optional author-provided prose explaining why the capability has this tier."""
        return self._reason

    def __call__(self, reason: str | None = None) -> OpSec:
        """Return an `OpSec` at the same level with the given author reason.

        Args:
            reason: Prose explaining why the capability has this OPSEC level.

        Returns:
            A new `OpSec` instance with the same level and default description.
        """
        return OpSec(level=self._level, reason=reason)

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, OpSec):
            return NotImplemented
        return (
            self._level == other._level
            and self._description == other._description
            and self._reason == other._reason
        )

    def __hash__(self) -> int:
        return hash((self._level, self._description, self._reason))

    def __repr__(self) -> str:
        return (
            f"OpSec(level={self._level!r}, "
            f"description={self._description!r}, "
            f"reason={self._reason!r})"
        )

    def to_json(self) -> dict[str, JsonValue]:
        """Serialize the OPSEC declaration to a JSON-compatible dictionary.

        Returns:
            A dictionary with keys `level`, `description`, and `reason`.
        """
        return {
            "level": str(self._level),
            "description": self._description,
            "reason": self._reason,
        }


OpSec.SILENT = OpSec(level=OpSecLevel.SILENT)
OpSec.LOW = OpSec(level=OpSecLevel.LOW)
OpSec.MODERATE = OpSec(level=OpSecLevel.MODERATE)
OpSec.HIGH = OpSec(level=OpSecLevel.HIGH)
OpSec.CRITICAL = OpSec(level=OpSecLevel.CRITICAL)
