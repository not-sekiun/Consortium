"""File tools for the harness agent, kept inside one workspace folder."""

import asyncio
import os
import time
from collections.abc import Iterator, Mapping, Sequence
from fnmatch import fnmatchcase
from pathlib import Path, PurePath
from stat import S_ISREG
from typing import Annotated, Any

from langchain.tools import BaseTool, ToolException, tool
from pydantic import Field

from consortium.harness.permissions.policy import Classification, Risk
from consortium.harness.permissions.tagging import risk

# About 4,000 tokens, below what the default history settings keep word for word.
_MAX_OUTPUT_CHARS = 16_000
_MAX_FILE_BYTES = 10 * 1024 * 1024
_MAX_RESULTS = 200
_MAX_LINE_CHARS = 300
# A walk runs in a thread, which cannot be cancelled, so it has to stop by itself.
_MAX_WALK_SECONDS = 20.0

# Matched against lower-case names.
_SECRET_FILES = (
    ".env",
    ".env.*",
    "*.pem",
    "*.key",
    "*.pfx",
    "*.p12",
    "*.kdbx",
    "id_rsa",
    "id_dsa",
    "id_ecdsa",
    "id_ed25519",
    "credentials",
    "credentials.*",
    ".netrc",
    "_netrc",
    ".pgpass",
    ".git-credentials",
    ".npmrc",
    ".pypirc",
)
# Listed, but not descended into.
_SKIPPED_DIRECTORIES = frozenset(
    {".git", ".venv", "node_modules", "__pycache__", ".worktrees"}
)

_NETWORK_PREFIXES = ("\\\\", "//", "\\/", "/\\")

type PositiveInt = Annotated[int, Field(ge=1)]


class Workspace:
    """The folder the file tools work in, and how risky a call on a path in it is.

    A path that leads out of the folder, through `..`, an absolute path or a link, is
    forbidden, and so are the harness's own files given as `protected`. A link inside
    the folder is refused too, with the path it leads to, so that the reviewer and the
    permission rules always see the real path.
    """

    def __init__(self, root: Path, protected: Sequence[Path]) -> None:
        self.root = root.resolve()
        self._protected = [path.resolve() for path in protected]

    def resolve(self, path: str) -> Path:
        return (self.root / path).resolve()

    def classify_read(self, args: Mapping[str, Any]) -> Classification:
        path = self._locate(args["path"])
        if isinstance(path, Classification):
            return path
        if _may_hold_secrets(path):
            return Classification(Risk.RISKY, f"'{path.name}' may hold secrets.")
        return Classification(Risk.SAFE, "It only reads a file in the workspace.")

    def classify_walk(self, args: Mapping[str, Any]) -> Classification:
        directory = args.get("directory", ".")
        path = self._locate(directory)
        if isinstance(path, Classification):
            return path
        return Classification(Risk.SAFE, "It only reads the workspace.")

    def classify_write(self, args: Mapping[str, Any]) -> Classification:
        path = self._locate(args["path"])
        if isinstance(path, Classification):
            return path
        if path.is_file() and path.stat().st_nlink > 1:
            return Classification(
                Risk.FORBIDDEN,
                f"'{path}' is a hard link: the same file can have another name outside "
                "the workspace.",
            )
        if any(part.lower() == ".git" for part in path.relative_to(self.root).parts):
            return Classification(
                Risk.FORBIDDEN, "Files in '.git' can make git run other programs."
            )
        if path.exists():
            return Classification(Risk.RISKY, f"It changes the existing '{path}'.")
        return Classification(Risk.RISKY, f"It creates '{path}'.")

    def walk(self, directory: str, pattern: str) -> Iterator[tuple[str, Path]]:
        """The entries whose path relative to `directory` matches the pattern, as
        workspace paths with forward slashes, in a stable order."""
        base = self.resolve(directory)
        if not base.is_dir():
            raise ToolException(f"'{directory}' is not a folder.")
        deadline = time.monotonic() + _MAX_WALK_SECONDS
        # `os.walk` does not follow links to folders, except for Windows junctions.
        for folder, subfolders, files in os.walk(base):
            entries = sorted([*subfolders, *files])
            subfolders[:] = sorted(
                name
                for name in subfolders
                if name not in _SKIPPED_DIRECTORIES
                and not os.path.isjunction(os.path.join(folder, name))
                and not self._is_protected(Path(folder, name))
            )
            for name in entries:
                if time.monotonic() > deadline:
                    raise ToolException(
                        "It took too long. Use a narrower directory or pattern."
                    )
                path = Path(folder, name)
                if not PurePath(path.relative_to(base)).full_match(pattern):
                    continue
                target = path.resolve()
                # A link can point out of the workspace.
                if not target.is_relative_to(self.root) or self._is_protected(target):
                    continue
                yield path.relative_to(self.root).as_posix(), target

    def _locate(self, given: str) -> Path | Classification:
        """The real path, or why a call on it is refused."""
        # Before anything looks the path up: that alone would connect to the host in
        # `\\host\share`, and log in to it with the user's Windows account.
        if os.name == "nt" and os.path.splitdrive(given)[0][:2] in _NETWORK_PREFIXES:
            return Classification(
                Risk.FORBIDDEN, f"'{given}' is a network or device path."
            )
        # Device names, `file:stream` and trailing dots name something other than
        # they appear to, so the checks on names would miss them.
        if os.name == "nt" and os.path.isreserved(given):
            return Classification(
                Risk.FORBIDDEN, f"Windows gives '{given}' a special meaning."
            )
        path = self.resolve(given)
        if not path.is_relative_to(self.root):
            return Classification(
                Risk.FORBIDDEN, f"'{path}' is outside the workspace '{self.root}'."
            )
        for entry in (path, *path.parents):
            if self._is_protected(entry):
                return Classification(
                    Risk.FORBIDDEN, f"'{path}' is part of the harness's own settings."
                )
            if entry == self.root:
                break
        if path != Path(os.path.normpath(self.root / given)):
            return Classification(
                Risk.FORBIDDEN,
                f"'{given}' goes through a link. Use the path it leads to: '{path}'.",
            )
        return path

    def _is_protected(self, path: Path) -> bool:
        if any(path.is_relative_to(protected) for protected in self._protected):
            return True
        # The same file by another name: a hard link, or other capitals on a file
        # system that ignores case.
        try:
            found = path.stat()
        except OSError:
            return False
        others = [entry for entry in self._protected if entry.exists()]
        if S_ISREG(found.st_mode) and found.st_nlink > 1:
            others += [file for entry in others for file in entry.rglob("*")]
        return any(os.path.samestat(found, other.stat()) for other in others)


def build_file_tools(workspace: Workspace) -> list[BaseTool]:
    """Return the tools that list, search, read and change files in the workspace."""

    @risk(workspace.classify_walk)
    @tool
    async def list_files(directory: str = ".", pattern: str = "*") -> str:
        """List files and folders in the workspace; folders end with a slash.

        The pattern is matched against paths relative to the directory: `*` lists only
        the directory itself, and `**/*.py` finds Python files at any depth.
        """

        def work() -> str:
            found: list[str] = []
            for name, target in workspace.walk(directory=directory, pattern=pattern):
                if len(found) == _MAX_RESULTS:
                    found.append(f"[only the first {_MAX_RESULTS} are listed]")
                    break
                found.append(f"{name}/" if target.is_dir() else name)
            return "\n".join(found) or "Nothing matches."

        return await asyncio.to_thread(work)

    @risk(workspace.classify_walk)
    @tool
    async def search_files(
        text: str, directory: str = ".", pattern: str = "**/*"
    ) -> str:
        """Find the lines that contain a text, as `path:line: content`.

        The text is matched literally, ignoring case; it is not a regular expression.
        The pattern limits which files are searched, as in list_files. Files that may
        hold secrets, binary files and very large files are skipped.
        """
        if not text:
            raise ToolException("The text to search for is empty.")
        wanted = text.lower()

        def work() -> str:
            found: list[str] = []
            for name, target in workspace.walk(directory=directory, pattern=pattern):
                if not target.is_file() or _may_hold_secrets(target):
                    continue
                try:
                    content = _read_text(target)
                except ToolException, OSError:
                    continue
                for number, line in enumerate(_lines(content), start=1):
                    if wanted not in line.lower():
                        continue
                    if len(found) == _MAX_RESULTS:
                        found.append(f"[only the first {_MAX_RESULTS} are listed]")
                        return "\n".join(found)
                    found.append(f"{name}:{number}: {line.strip()[:_MAX_LINE_CHARS]}")
            return "\n".join(found) or "Nothing matches."

        return await asyncio.to_thread(work)

    @risk(workspace.classify_read)
    @tool
    async def read_file(
        path: str, offset: PositiveInt = 1, limit: PositiveInt = 500
    ) -> str:
        """Read a UTF-8 text file in the workspace, from line `offset` (the first is 1).

        A long file comes in parts: a last line in square brackets then says which
        lines were returned and how many there are.
        """
        content = await asyncio.to_thread(_read_text, workspace.resolve(path))
        lines = _lines(content)
        if offset > len(lines):
            raise ToolException(f"'{path}' has only {len(lines)} lines.")
        part: list[str] = []
        size = 0
        for line in lines[offset - 1 : offset - 1 + limit]:
            size += len(line) + 1
            if part and size > _MAX_OUTPUT_CHARS:
                break
            part.append(line)
        shown = "\n".join(part)
        # Only a first line that is too long by itself gets here.
        if len(shown) > _MAX_OUTPUT_CHARS:
            shown = shown[:_MAX_OUTPUT_CHARS] + "\n[the rest of this line is cut]"
        last = offset - 1 + len(part)
        if offset > 1 or last < len(lines):
            shown += f"\n[lines {offset}-{last} of {len(lines)}]"
        return shown

    # The two below have no `await` between reading and writing, so calls the model
    # makes in parallel cannot undo each other's changes.

    @risk(workspace.classify_write)
    @tool
    async def write_file(path: str, content: str) -> str:
        """Create a text file in the workspace, or replace all of an existing one.

        Missing parent folders are created. Use edit_file to change part of a file.
        """
        target = workspace.resolve(path)
        # Writing to a pipe could block for ever.
        if target.exists() and not target.is_file():
            raise ToolException(f"'{path}' is not a file.")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content.encode("utf-8"))
        return f"Wrote {len(content)} characters to {path}."

    @risk(workspace.classify_write)
    @tool
    async def edit_file(path: str, old_text: str, new_text: str) -> str:
        """Replace one piece of text in a workspace file.

        `old_text` must match the file exactly, whitespace included, and occur once:
        include enough of the lines around it to make it unique.
        """
        target = workspace.resolve(path)
        content = _read_text(target)
        # The model sees and writes `\n`, whatever the file uses.
        if "\r\n" in content:
            old_text = old_text.replace("\r\n", "\n").replace("\n", "\r\n")
            new_text = new_text.replace("\r\n", "\n").replace("\n", "\r\n")
        first = content.find(old_text) if old_text else -1
        # Not `count()`, which misses occurrences that overlap.
        if first == -1 or content.find(old_text, first + 1) != -1:
            raise ToolException(
                f"old_text must occur exactly once in '{path}', but it "
                f"{'does not occur' if first == -1 else 'occurs more than once'}. "
                "Nothing was changed."
            )
        target.write_bytes(content.replace(old_text, new_text).encode("utf-8"))
        return f"Edited {path}."

    return [list_files, search_files, read_file, write_file, edit_file]


def _may_hold_secrets(path: Path) -> bool:
    name = path.name.lower()
    return any(fnmatchcase(name, pattern) for pattern in _SECRET_FILES)


def _lines(content: str) -> list[str]:
    lines = content.replace("\r\n", "\n").split("\n")
    # A newline at the end closes the last line rather than starting another.
    if len(lines) > 1 and not lines[-1]:
        lines.pop()
    return lines


def _read_text(path: Path) -> str:
    # Also keeps out pipes and devices, which could block for ever.
    if not path.is_file():
        raise ToolException(f"'{path}' is not a file.")
    if path.stat().st_size > _MAX_FILE_BYTES:
        raise ToolException(f"'{path}' is larger than {_MAX_FILE_BYTES} bytes.")
    data = path.read_bytes()
    try:
        content = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ToolException(f"'{path}' is not a UTF-8 text file.") from exc
    if "\0" in content:
        raise ToolException(f"'{path}' is a binary file.")
    return content
