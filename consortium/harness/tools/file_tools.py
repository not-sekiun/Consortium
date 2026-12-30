"""File tools for the harness agent, kept inside one workspace folder."""

import asyncio
import os
import re
import threading
import time
import zipfile
from collections.abc import Callable, Iterator, Mapping, Sequence
from fnmatch import fnmatchcase
from pathlib import Path, PurePath
from stat import S_ISREG
from typing import IO, Annotated, Any

from langchain.tools import BaseTool, ToolException, tool
from pydantic import Field

from consortium.harness.permissions.policy import Classification, Risk
from consortium.harness.permissions.tagging import risk

# About 4,000 tokens, below what the default history settings keep word for word.
_MAX_OUTPUT_CHARS = 16_000
_MAX_FILE_BYTES = 10 * 1024 * 1024
# Said when a file is not there: models look here for the files of the hosts they work on.
_ONLY_LOCAL = (
    "The workspace is a folder on the operator's own computer. The files of other hosts "
    "are not in it: to read one, run a command on that host."
)
_MAX_RESULTS = 200
_MAX_LINE_CHARS = 300
# A walk runs in a thread, which cannot be cancelled, so it has to stop by itself.
_MAX_WALK_SECONDS = 20.0
_MAX_PACK_ENTRIES = 10_000
_MAX_PACK_BYTES = 500 * 1024 * 1024
_MAX_UPLOAD_BYTES = 500 * 1024 * 1024
_PACK_CHUNK_SIZE = 65_536

_ARCHIVE_EXTENSIONS = (".zip", ".tar", ".tar.gz", ".tar.bz2", ".tar.xz", ".tgz")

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

    A path that leads out of the folder is forbidden, and so are the harness's own files
    given as `protected`. Inside the folder, only a file's plain path from the root is
    accepted, not an absolute one or one through a link. Any other is refused with the
    path to use, so that the reviewer and the permission rules always see that one.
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

    def classify_upload(self, args: Mapping[str, Any]) -> Classification:
        """Classify uploading a workspace file or directory to a Consortium server."""
        path = self._locate(args["path"])
        if isinstance(path, Classification):
            return path
        if any(part.lower() == ".git" for part in path.relative_to(self.root).parts):
            return Classification(Risk.FORBIDDEN, "Files in '.git' cannot be uploaded.")
        server = args.get("server")
        destination = f" to server {server!r}" if isinstance(server, str) else ""
        if path.is_dir():
            return Classification(
                Risk.RISKY,
                f"It packs and uploads the directory '{path}'{destination}.",
            )
        notes: list[str] = []
        if _may_hold_secrets(path):
            notes.append(f"'{path.name}' may hold secrets.")
        if args.get("is_directory") or path.name.lower().endswith(_ARCHIVE_EXTENSIONS):
            notes.append("Archive contents are not inspected for secrets.")
        suffix = f" {' '.join(notes)}" if notes else ""
        return Classification(Risk.RISKY, f"It uploads '{path}'{destination}.{suffix}")

    def open_for_upload(self, path: str) -> IO[bytes]:
        """Re-verify a workspace file and open it for binary upload without following links."""
        check = self.classify_upload({"path": path})
        if check.risk is Risk.FORBIDDEN:
            raise ToolException(check.reason)
        target = self.resolve(path)
        if not target.exists():
            raise ToolException(f"'{path}' does not exist.")
        if target.is_symlink():
            raise ToolException(f"'{path}' is a symbolic link.")
        # Reject pipes/devices before opening so open() cannot block on a FIFO.
        if not target.is_file():
            raise ToolException(f"'{path}' is not a regular file.")
        handle = self._open_regular_file(target=target, display_path=path)
        try:
            fstat = os.fstat(handle.fileno())
            if fstat.st_size > _MAX_UPLOAD_BYTES:
                raise ToolException(
                    f"'{path}' exceeds the {_MAX_UPLOAD_BYTES} byte upload limit."
                )
        except BaseException:
            handle.close()
            raise
        return handle

    def _open_regular_file(
        self,
        target: Path,
        display_path: str,
        *,
        expected_stat: os.stat_result | None = None,
    ) -> IO[bytes]:
        extra_flags = getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        if extra_flags:

            def _opener(file_path: str, flags: int) -> int:
                return os.open(file_path, flags | extra_flags)

            handle: IO[bytes] = open(target, "rb", opener=_opener)
        else:
            handle = target.open("rb")
        try:
            fstat = os.fstat(handle.fileno())
            if not S_ISREG(fstat.st_mode):
                raise ToolException(f"'{display_path}' is not a regular file.")
            if expected_stat is not None:
                if not os.path.samestat(fstat, expected_stat):
                    raise ToolException(f"'{display_path}' changed while packing.")
            elif not os.path.samestat(fstat, target.stat()):
                raise ToolException(f"'{display_path}' changed while opening.")
            if self._is_protected_stat(fstat):
                raise ToolException(
                    f"'{display_path}' is part of the harness's own settings."
                )
        except BaseException:
            handle.close()
            raise
        return handle

    def pack_directory(
        self,
        directory: str,
        archive_path: Path,
        *,
        cancel: threading.Event | None = None,
    ) -> list[str]:
        """Pack a workspace directory into a ZIP archive safely and return skipped paths.

        Skips `.git` directories and files, symlinks, Windows junctions, protected paths,
        multi-hardlink files, and non-regular files. Refuses if any file inside matches
        the secret-file patterns, or if a subfolder cannot be read, or if limits are
        exceeded.
        """
        check = self.classify_upload({"path": directory})
        if check.risk is Risk.FORBIDDEN:
            raise ToolException(check.reason)
        base = self.resolve(directory)
        if not base.is_dir():
            raise ToolException(f"'{directory}' is not a folder.")
        deadline = time.monotonic() + _MAX_WALK_SECONDS

        def _check_limits() -> None:
            if cancel is not None and cancel.is_set():
                raise ToolException("Directory packing was cancelled.")
            if time.monotonic() > deadline:
                raise ToolException(
                    "Packing the directory took too long. Choose a smaller folder."
                )

        def _on_walk_error(exc: OSError) -> None:
            raise ToolException(f"Cannot read folder while packing: {exc}") from exc

        dir_entries: list[str] = []
        file_entries: list[tuple[Path, str, os.stat_result]] = []
        skipped: list[str] = []
        scanned_bytes = 0

        for folder, subfolders, files in os.walk(
            base, followlinks=False, onerror=_on_walk_error
        ):
            _check_limits()
            kept_subfolders: list[str] = []
            for name in sorted(subfolders):
                _check_limits()
                sub_path = Path(folder, name)
                rel = sub_path.relative_to(base).as_posix() + "/"
                if name.lower() == ".git":
                    skipped.append(rel)
                    continue
                if sub_path.is_symlink() or os.path.isjunction(str(sub_path)):
                    skipped.append(rel)
                    continue
                target = sub_path.resolve()
                if not target.is_relative_to(self.root) or self._is_protected(target):
                    skipped.append(rel)
                    continue
                kept_subfolders.append(name)
                dir_entries.append(sub_path.relative_to(base).as_posix())
                if len(dir_entries) + len(file_entries) > _MAX_PACK_ENTRIES:
                    raise ToolException(
                        f"Directory has more than {_MAX_PACK_ENTRIES} entries to pack."
                    )
            subfolders[:] = kept_subfolders

            for name in sorted(files):
                _check_limits()
                entry = Path(folder, name)
                rel = entry.relative_to(base).as_posix()
                if name.lower() == ".git":
                    skipped.append(rel)
                    continue
                if entry.is_symlink():
                    skipped.append(rel)
                    continue
                target = entry.resolve()
                if (
                    not target.is_relative_to(self.root)
                    or self._is_protected(entry)
                    or self._is_protected(target)
                ):
                    skipped.append(rel)
                    continue
                if not entry.is_file():
                    skipped.append(rel)
                    continue
                entry_stat = entry.stat()
                if entry_stat.st_nlink > 1:
                    skipped.append(rel)
                    continue
                if _may_hold_secrets(entry):
                    ws_rel = entry.relative_to(self.root).as_posix()
                    raise ToolException(
                        f"Refusing to bundle potential secret file '{ws_rel}' in a "
                        "directory upload. Upload it explicitly by path if intended."
                    )
                scanned_bytes += entry_stat.st_size
                if scanned_bytes > _MAX_PACK_BYTES:
                    raise ToolException(
                        f"Directory exceeds the {_MAX_PACK_BYTES} byte upload limit."
                    )
                file_entries.append((entry, rel, entry_stat))
                if len(dir_entries) + len(file_entries) > _MAX_PACK_ENTRIES:
                    raise ToolException(
                        f"Directory has more than {_MAX_PACK_ENTRIES} entries to pack."
                    )

        written_bytes = 0
        try:
            with zipfile.ZipFile(
                archive_path,
                mode="w",
                compression=zipfile.ZIP_DEFLATED,
                strict_timestamps=False,
            ) as archive:
                # Create directory entries by name without re-statting disk, so a folder
                # swapped for a file/link after scanning cannot be read as file content.
                for arcname in dir_entries:
                    _check_limits()
                    archive.mkdir(arcname)
                for file_path, arcname, expected_stat in file_entries:
                    _check_limits()
                    with self._open_regular_file(
                        target=file_path,
                        display_path=arcname,
                        expected_stat=expected_stat,
                    ) as source:
                        zinfo = zipfile.ZipInfo.from_file(
                            file_path,
                            arcname=arcname,
                            strict_timestamps=False,
                        )
                        zinfo.compress_type = zipfile.ZIP_DEFLATED
                        with archive.open(zinfo, "w") as destination:
                            while chunk := source.read(_PACK_CHUNK_SIZE):
                                _check_limits()
                                written_bytes += len(chunk)
                                if written_bytes > _MAX_PACK_BYTES:
                                    raise ToolException(
                                        f"Directory exceeds the {_MAX_PACK_BYTES} byte "
                                        "upload limit."
                                    )
                                destination.write(chunk)
        except (ValueError, UnicodeError) as exc:
            raise ToolException(f"Cannot pack directory into ZIP: {exc}") from exc

        return skipped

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
        relative = path.relative_to(self.root)
        if Path(os.path.normpath(given)) != relative:
            return Classification(
                Risk.FORBIDDEN,
                f"'{given}' is an absolute path, leaves the workspace and comes back, or "
                f"goes through a link. Use '{relative.as_posix()}' instead.",
            )
        # Models take the workspace's name for a folder in it.
        if relative.parts and relative.parts[0].lower() == "workspace":
            if not (self.root / relative.parts[0]).exists():
                inside = Path(*relative.parts[1:]).as_posix()
                return Classification(
                    Risk.FORBIDDEN,
                    f"Paths already start in the workspace, and it has no folder "
                    f"'{relative.parts[0]}'. Use '{inside}' instead.",
                )
        return path

    def _is_protected(self, path: Path) -> bool:
        if any(path.is_relative_to(protected) for protected in self._protected):
            return True
        try:
            found = path.stat()
        except OSError:
            return False
        return self._is_protected_stat(found)

    def _is_protected_stat(self, found: os.stat_result) -> bool:
        # The same file by another name: a hard link, or other capitals on a file
        # system that ignores case.
        others = [entry for entry in self._protected if entry.exists()]
        if S_ISREG(found.st_mode) and found.st_nlink > 1:
            others += [file for entry in others for file in entry.rglob("*")]
        return any(os.path.samestat(found, other.stat()) for other in others)


def build_file_tools(
    workspace: Workspace, classify_read: Callable[[str], Classification]
) -> list[BaseTool]:
    """Return the tools that list, search, read and change files in the workspace.

    `classify_read` gives the risk of `read_file` on a path, the operator's rules
    included, so that a search returns nothing that `read_file` would not.
    """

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
            return "\n".join(found) or f"Nothing matches. {_ONLY_LOCAL}"

        return await asyncio.to_thread(work)

    @risk(workspace.classify_walk)
    @tool
    async def search_files(
        text: str, directory: str = ".", pattern: str = "**/*"
    ) -> str:
        """Find the lines that contain a text, as `path:line: content`.

        The text is matched literally, ignoring case; it is not a regular expression.
        The pattern limits which files are searched, as in list_files. Files that
        read_file refuses or needs approval for, such as ones that may hold secrets,
        are skipped, and so are binary and very large files.
        """
        if not text:
            raise ToolException("The text to search for is empty.")
        wanted = text.lower()

        def work() -> str:
            found: list[str] = []
            for name, target in workspace.walk(directory=directory, pattern=pattern):
                if not target.is_file() or classify_read(name).risk is not Risk.SAFE:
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
            return "\n".join(found) or f"Nothing matches. {_ONLY_LOCAL}"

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
        target.write_bytes(_encode(content))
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
        # The model sees and writes `\n`, whatever the file uses, which can be both.
        lines = old_text.replace("\r\n", "\n").split("\n")
        pattern = re.compile(r"(?:\r\n|(?<!\r)\n)".join(map(re.escape, lines)))
        found = pattern.search(content) if old_text else None
        # Not `findall()`, which misses occurrences that overlap.
        if found is None or pattern.search(content, found.start() + 1):
            raise ToolException(
                f"old_text must occur exactly once in '{path}', but it "
                f"{'does not occur' if found is None else 'occurs more than once'}. "
                "Nothing was changed."
            )
        new_text = new_text.replace("\r\n", "\n")
        # The ending of the first line that is changed, or of the one before the last.
        newline = content.find("\n", found.start())
        if newline == -1:
            newline = content.rfind("\n")
        if newline > 0 and content[newline - 1] == "\r":
            new_text = new_text.replace("\n", "\r\n")
        target.write_bytes(
            _encode(content[: found.start()] + new_text + content[found.end() :])
        )
        return f"Edited {path}."

    return [list_files, search_files, read_file, write_file, edit_file]


def _may_hold_secrets(path: Path) -> bool:
    name = path.name.lower()
    return any(fnmatchcase(name, pattern) for pattern in _SECRET_FILES)


def _encode(content: str) -> bytes:
    try:
        return content.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise ToolException(
            "The text has a character that UTF-8 cannot encode, such as half of an "
            "emoji. Nothing was changed."
        ) from exc


def _lines(content: str) -> list[str]:
    lines = content.replace("\r\n", "\n").split("\n")
    # A newline at the end closes the last line rather than starting another.
    if len(lines) > 1 and not lines[-1]:
        lines.pop()
    return lines


def _read_text(path: Path) -> str:
    # Also keeps out pipes and devices, which could block for ever.
    if not path.is_file():
        raise ToolException(f"'{path}' is not a file. {_ONLY_LOCAL}")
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
