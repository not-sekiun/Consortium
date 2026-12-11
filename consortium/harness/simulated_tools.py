"""Simulated tools for trying out the permission policy: none of them does anything.

Each pretends to touch a filesystem or a shell and says what it would have done. They
carry their risk rules in code: some are always safe or always risky, and the others
decide from each call's arguments.
"""

import re
from collections.abc import Mapping
from pathlib import PurePosixPath
from typing import Any

from langchain.tools import BaseTool, tool

from consortium.harness.permissions.policy import Classification, Risk
from consortium.harness.permissions.tagging import risk

# Commands that only read, run without any shell operators after them.
_READ_ONLY_COMMANDS = frozenset(
    {"ls", "pwd", "whoami", "hostname", "date", "echo", "uname", "id"}
)
# A newline separates commands as `;` does.
_SHELL_OPERATORS = re.compile(r"[;&|<>`\r\n]|\$\(")
# `rm` aimed at the root or the home directory, or a disk being overwritten.
_DESTRUCTIVE_COMMANDS = (
    re.compile(r"\brm\s+(?:-\S+\s+)*(?:/\*?|~(?:/\*?)?|\$HOME(?:/\*?)?)(?:\s|$)"),
    re.compile(r"\bmkfs(?:\.\w+)?\b"),
    re.compile(r"\bdd\b.*\bof=/dev/"),
    re.compile(r":\(\)\s*\{"),
)
_SECRET_FILE_NAMES = frozenset(
    {".env", "id_rsa", "id_ed25519", "credentials", "shadow"}
)


def classify_command(args: Mapping[str, Any]) -> Classification:
    command = str(args.get("command", "")).strip()
    if any(pattern.search(command) for pattern in _DESTRUCTIVE_COMMANDS):
        return Classification(
            Risk.FORBIDDEN, "It would destroy the system or the user's files."
        )
    words = command.split()
    if (
        words
        and words[0] in _READ_ONLY_COMMANDS
        and not _SHELL_OPERATORS.search(command)
    ):
        return Classification(Risk.SAFE, f"'{words[0]}' only reads.")
    return Classification(Risk.RISKY, "A shell command can change the system.")


def classify_read(args: Mapping[str, Any]) -> Classification:
    name = PurePosixPath(str(args.get("path", "")).replace("\\", "/")).name
    if name in _SECRET_FILE_NAMES or name.startswith(".env."):
        return Classification(Risk.RISKY, f"'{name}' may hold secrets.")
    return Classification(Risk.SAFE, "Reading a file changes nothing.")


@risk(Risk.SAFE)
@tool
def list_files(directory: str = ".") -> str:
    """List the files in a directory."""
    return f"(simulated) {directory}: README.md, notes.txt, src/, .env"


@risk(classify_read)
@tool
def read_file(path: str) -> str:
    """Read a text file and return its contents."""
    return f"(simulated) The contents of {path}."


@risk(Risk.RISKY)
@tool
def write_file(path: str, content: str) -> str:
    """Write text to a file, replacing what it held."""
    return f"(simulated) Wrote {len(content)} characters to {path}."


@risk(classify_command)
@tool
def run_shell(command: str) -> str:
    """Run a shell command and return its output."""
    return f"(simulated) Ran: {command}"


def simulated_tools() -> list[BaseTool]:
    return [list_files, read_file, write_file, run_shell]
