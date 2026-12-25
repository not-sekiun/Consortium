"""A record of the permission decisions on the agent's tool calls.

Each event is one JSON line in a file per day, so the log can be searched, rotated and
read by other tools. Two kinds of event are written:

- `call`: a call about to run, or refused, with what decided it.
- `review`: the answer a person gave when a call needed approval.

Arguments that look like secrets are redacted, and long text is cut short.
"""

import json
import re
import threading
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from consortium.harness.exceptions import ModelConfigError
from consortium.harness.permissions.policy import Classification, Permissions

# Argument names whose values are never written.
_SECRET_NAME = re.compile(
    r"pass(word|phrase)?|secret|token|api[_-]?key|private[_-]?key|credential"
    r"|auth(?!ors?(?![a-z]))|cookie|session[_-]?id|(?:^|[_-])keys?(?:$|[_-])"
    r"|(?:^|[_-])psk(?:$|[_-])|pre[_-]?shared|encryptionkey|\bpwd\b|\bjwt\b",
    re.IGNORECASE,
)
# Camel-case key/PSK names such as `aesKey`, `AESKey`, `aes256Key`, `wifiPSK`,
# `pskValue`, or `keyMaterial`.
_CAMEL_SECRET_NAME = re.compile(
    r"[a-z0-9](?:Keys?|Psk|PSK)$|[A-Z]{2,}(?:Keys?|PSK)$|^psk[A-Z]|^key[A-Z]"
)
# Sensitive headers and bearer tokens inside text, such as a command or a list of custom
# headers. Only the secret itself is replaced, so the log still says what ran. A header
# in quotes ends with them, any other with its line.
_SECRET_HEADER = r"\b(?:(?:proxy-)?authorization|x-api-key|x-auth-token|(?:set-)?cookie)[ \t]*:[ \t]*"
_SECRET_VALUE = re.compile(
    rf"((?<=[\"']){_SECRET_HEADER})[^\"'\r\n]+"
    rf"|({_SECRET_HEADER})[^\r\n]+"
    r"|(\bbearer[ \t]+)[^\s\"']+",
    re.IGNORECASE,
)
_REDACTED = "[redacted]"
# Enough to read a command or a path; file contents are cut short.
_MAX_TEXT = 2000


class AuditLog:
    """Appends permission events to `<directory>/audit-<date>.jsonl`.

    One harness session writes under one session id, so its events can be picked out
    of a day's file. Without a directory nothing is written.
    """

    def __init__(
        self,
        directory: Path | None,
        *,
        session: str | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._directory = directory
        self.session = uuid4().hex if session is None else session
        self._clock = clock
        self._lock = threading.Lock()
        if directory is not None:
            # Fail at startup, not at the first tool call.
            try:
                directory.mkdir(parents=True, exist_ok=True)
                with self._path(self._clock()).open("a", encoding="utf-8"):
                    pass
            except OSError as exc:
                raise ModelConfigError(
                    f"Cannot write the permission audit log in '{directory}': {exc}"
                ) from exc

    @property
    def enabled(self) -> bool:
        return self._directory is not None

    def call(
        self,
        *,
        call_id: str | None,
        tool: str,
        args: Mapping[str, Any],
        classification: Classification,
        permissions: Permissions,
        outcome: str,
        decided_by: str,
        edited: bool = False,
    ) -> bool:
        """A call that is about to run (`allowed`) or that was `refused`.

        False if the event could not be written.
        """
        return self._write(
            {
                "event": "call",
                "call_id": call_id,
                "tool": tool,
                "args": _safe(args),
                "risk": classification.risk.value,
                "reason": classification.reason,
                "mode": permissions.mode.value,
                "bypass": permissions.bypass,
                "outcome": outcome,
                "decided_by": decided_by,
                "edited": edited,
            }
        )

    def review(
        self,
        *,
        call_id: str | None,
        tool: str,
        args: Mapping[str, Any],
        classification: Classification,
        answer: str,
        edited_args: Mapping[str, Any] | None = None,
        message: str = "",
    ) -> bool:
        """The reviewer's answer to a call that needed approval.

        False if the event could not be written.
        """
        event: dict[str, Any] = {
            "event": "review",
            "call_id": call_id,
            "tool": tool,
            "args": _safe(args),
            "risk": classification.risk.value,
            "reason": classification.reason,
            "answer": answer,
        }
        if edited_args is not None:
            event["edited_args"] = _safe(edited_args)
        if message:
            event["message"] = _cut(message)
        return self._write(event)

    def _write(self, event: dict[str, Any]) -> bool:
        if self._directory is None:
            return True
        now = self._clock()
        line = json.dumps(
            {"time": now.isoformat(), "session": self.session, **event},
            default=str,
        )
        with self._lock:
            try:
                # The folder may have been removed since the harness started.
                self._directory.mkdir(parents=True, exist_ok=True)
                with self._path(now).open("a", encoding="utf-8") as file:
                    file.write(line + "\n")
            except OSError:
                return False
        return True

    def _path(self, now: datetime) -> Path:
        assert self._directory is not None
        return self._directory / f"audit-{now.date().isoformat()}.jsonl"


def _safe(value: Any, name: str = "") -> Any:
    """The value with secrets redacted and long text cut short."""
    if name and (_SECRET_NAME.search(name) or _CAMEL_SECRET_NAME.search(name)):
        return _REDACTED
    if isinstance(value, Mapping):
        return {str(key): _safe(item, str(key)) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_safe(item) for item in value]
    if isinstance(value, str):
        return _cut(
            _SECRET_VALUE.sub(
                lambda match: f"{match[match.lastindex]}{_REDACTED}", value
            )
        )
    return value


def _cut(text: str) -> str:
    if len(text) <= _MAX_TEXT:
        return text
    return f"{text[:_MAX_TEXT]}... ({len(text) - _MAX_TEXT} more characters)"
