import asyncio
import dataclasses
import enum
import json
import os
import pathlib
import platform
import re
import shutil
import signal
import subprocess
import sys
from collections.abc import Collection
from typing import NoReturn

import packaging.requirements as requirements
import packaging.specifiers as specifiers
import tomlkit
from pydantic import ValidationError
from rich.console import Console
from rich.panel import Panel
from rich.text import Text
from tomlkit.exceptions import ParseError

from consortium.server.models.extension_models import (
    ExtensionManifestModel,
    ExtensionType,
)
from consortium.server.services.extensions.extension_discovery import (
    find_extension_manifests,
)
from consortium.server.utils.error_utils import format_validation_error

_console = Console(emoji=False)

_IS_WINDOWS = sys.platform == "win32"

# Substrings in uv output that indicate the failure is caused by a specific
# extension's declared dependencies / pyproject file (and is therefore attributable
# and recoverable by dropping that member), as opposed to a transient or
# environmental failure (network, disk, uv itself) which should abort startup.
_ATTRIBUTABLE_UV_ERROR_MARKERS = (
    "No solution found when resolving dependencies",
    "Failed to parse",
    "is missing a `pyproject.toml`",
    "are both named",  # duplicate package name error
    "Failed to build",
    "Distribution not found at",  # a path in `tool.uv.sources` that does not exist
)

_MAX_FAILURE_DETAIL_CHARS = 1200

# The `[project]` name in the root pyproject.toml.
_ROOT_PROJECT_NAME = "consortium"


class _ExtensionDependencySyncResult(enum.Enum):
    SUCCESS = enum.auto()
    RESTART = enum.auto()
    FAILURE = enum.auto()


@dataclasses.dataclass
class _ExtensionSyncFailure:
    member: str  # extension folder path relative to the repository root
    reason: str  # short human-readable summary
    detail: str = ""  # raw error output / exception text


def _check_uv_exists() -> _ExtensionDependencySyncResult:
    if not shutil.which("uv"):
        _console.print(
            "Failed to launch server pre-flight checks, startup aborted. Could not "
            "find the uv binary on the system PATH. Either uv is not installed or not "
            "on the system PATH."
        )
        return _ExtensionDependencySyncResult.FAILURE
    return _ExtensionDependencySyncResult.SUCCESS


def _consortium_root_path() -> pathlib.Path:
    return pathlib.Path(__file__).resolve().parents[2]


async def _run_command_async(command: list[str]) -> tuple[int, str, str]:
    proc = await asyncio.create_subprocess_exec(
        *command,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if _IS_WINDOWS else 0,
    )  # use `CREATE_NEW_PROCESS_GROUP` flag so that CTRL-C does not interrupt the running process
    try:
        stdout, stderr = await proc.communicate()
        return (
            proc.returncode,
            stdout.decode(errors="replace"),
            stderr.decode(errors="replace"),
        )
    except asyncio.CancelledError, KeyboardInterrupt:
        proc.kill()
        await proc.wait()  # reap it, ensures pipes are actually torn down
        raise


def _read_toml_file(path: pathlib.Path) -> tomlkit.TOMLDocument | None:
    with path.open("r", encoding="utf-8") as f:
        try:
            return tomlkit.parse(f.read())
        except ParseError as exc:
            error_text = Text(
                "Failed to run server pre-flight checks, startup aborted. "
                f"Could not parse '{path}':",
                style="bold red",
            )
            error_text.append(f"\n {exc}")
            _console.print(error_text)
            return None


def _write_toml_file(path: pathlib.Path, data: tomlkit.TOMLDocument) -> None:
    # Newline as an empty string preserves CRLF
    with path.open("w", newline="", encoding="utf-8") as f:
        f.write(tomlkit.dumps(data))


def _normalize_name(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _truncate_detail(detail: str) -> str:
    detail = detail.strip()
    if len(detail) <= _MAX_FAILURE_DETAIL_CHARS:
        return detail
    return detail[:_MAX_FAILURE_DETAIL_CHARS] + "\n[... output truncated ...]"


def _load_extension_manifest(
    manifest_path: pathlib.Path,
    member: str,
) -> ExtensionManifestModel | _ExtensionSyncFailure:
    """Read and validate an extension's manifest.json.

    A manifest without a `type` is a failure, as the server will not load that extension.
    The folder an extension is in does not matter.

    Returns the parsed manifest on success or an `_ExtensionSyncFailure` describing
    what is wrong with it.
    """
    try:
        with manifest_path.open("r", encoding="utf-8") as f:
            raw_manifest = json.load(f)
    except (ValueError, OSError) as exc:
        return _ExtensionSyncFailure(
            member=member,
            reason="Could not read manifest.json",
            detail=str(exc),
        )

    try:
        manifest = ExtensionManifestModel.model_validate(raw_manifest)
    except ValidationError as exc:
        return _ExtensionSyncFailure(
            member=member,
            reason="Invalid manifest.json",
            detail=format_validation_error(exc),
        )

    return manifest


def _load_extension_pyproject_name(
    pyproject_path: pathlib.Path,
    member: str,
) -> str | _ExtensionSyncFailure:
    """Read an extension's pyproject.toml and return its normalized project name.

    Validates what uv requires of a workspace member so that a broken file becomes a
    per-extension failure here instead of a whole-workspace `uv lock` error later.
    """
    try:
        with pyproject_path.open("r", encoding="utf-8") as f:
            data = tomlkit.parse(f.read())
    except (ParseError, UnicodeDecodeError, OSError) as exc:
        return _ExtensionSyncFailure(
            member=member,
            reason="Could not parse pyproject.toml",
            detail=str(exc),
        )

    project = data.get("project")
    if not isinstance(project, dict):
        return _ExtensionSyncFailure(
            member=member,
            reason="Invalid pyproject.toml",
            detail="Missing the required '[project]' table",
        )

    name = project.get("name")
    if not isinstance(name, str) or not name.strip():
        return _ExtensionSyncFailure(
            member=member,
            reason="Invalid pyproject.toml",
            detail="'[project]' table is missing a non-empty 'name' field",
        )

    version = project.get("version")
    if not isinstance(version, str) or not version.strip():
        return _ExtensionSyncFailure(
            member=member,
            reason="Invalid pyproject.toml",
            detail=(
                "'[project]' table is missing a 'version' field. uv requires every "
                "workspace member to declare a literal version, e.g. version = "
                '"0.0.0"'
            ),
        )

    dependencies = project.get("dependencies", [])
    if not isinstance(dependencies, list):
        return _ExtensionSyncFailure(
            member=member,
            reason="Invalid pyproject.toml",
            detail="'dependencies' is not a list",
        )
    for dependency in dependencies:
        try:
            requirements.Requirement(dependency)
        except (requirements.InvalidRequirement, TypeError) as exc:
            return _ExtensionSyncFailure(
                member=member,
                reason="Invalid pyproject.toml",
                detail=f"'{dependency}' in 'dependencies' is not valid: {exc}",
            )

    # uv lists every member when their Python requirements conflict, so its output does
    # not tell which one is at fault.
    requires_python = project.get("requires-python", "")
    python_version = platform.python_version()
    try:
        is_compatible = specifiers.SpecifierSet(requires_python).contains(
            python_version, prereleases=True
        )
    except (specifiers.InvalidSpecifier, TypeError, AttributeError) as exc:
        return _ExtensionSyncFailure(
            member=member,
            reason="Invalid pyproject.toml",
            detail=f"'requires-python' is not valid: {exc}",
        )
    if not is_compatible:
        return _ExtensionSyncFailure(
            member=member,
            reason="Incompatible Python version",
            detail=(
                f"It requires Python {requires_python}, and the server runs on "
                f"{python_version}"
            ),
        )

    return _normalize_name(name)


def _discover_extensions(
    extensions_path: pathlib.Path,
    consortium_root_path: pathlib.Path,
    disabled_types: Collection[ExtensionType],
) -> tuple[dict[str, str], set[str], list[_ExtensionSyncFailure]]:
    """Walk the extensions tree and collect workspace member candidates.

    Returns a map of normalized project name -> member path (relative to the
    repository root, POSIX separators as required by TOML/uv), the names in it that are
    not to be installed, and a list of per-extension failures for anything that could
    not be validated.

    Extensions disabled by their manifest are skipped entirely: they are never loaded,
    so their dependencies are not installed. Those of a disabled type are not installed
    either, but stay in the workspace: a type can be disabled for a single run, which
    must not rewrite `pyproject.toml` or lose the versions `uv.lock` pins. Dependencies
    that are already installed stay installed, as the sync is inexact.
    """
    name_to_member_map: dict[str, str] = {}
    not_installed: set[str] = set()
    failures: list[_ExtensionSyncFailure] = []

    for manifest_path in find_extension_manifests(directory=extensions_path):
        extension_dir = manifest_path.parent
        member = extension_dir.relative_to(consortium_root_path).as_posix()

        manifest = _load_extension_manifest(manifest_path=manifest_path, member=member)
        if isinstance(manifest, _ExtensionSyncFailure):
            failures.append(manifest)
            continue

        if not manifest.enabled:
            continue

        extension_pyproject_path = extension_dir / "pyproject.toml"
        if not extension_pyproject_path.exists():
            # Extensions with no third-party dependencies don't need a pyproject and
            # don't participate in the workspace at all
            continue

        name = _load_extension_pyproject_name(extension_pyproject_path, member=member)
        if isinstance(name, _ExtensionSyncFailure):
            failures.append(name)
            continue

        if name in name_to_member_map:
            failures.append(
                _ExtensionSyncFailure(
                    member=member,
                    reason="Duplicate project name",
                    detail=(
                        f"Project name '{name}' is already used by workspace member "
                        f"'{name_to_member_map[name]}'. uv requires workspace member "
                        f"names to be unique."
                    ),
                )
            )
            continue

        name_to_member_map[name] = member
        if manifest.type in disabled_types:
            not_installed.add(name)

    return name_to_member_map, not_installed, failures


def _set_workspace_members(
    pyproject_toml_data: tomlkit.TOMLDocument,
    pyproject_toml_file: pathlib.Path,
    members: list[str],
) -> None:
    """Overwrite `tool.uv.workspace.members` with exactly the given member list.

    The list is fully reconciled (not appended to) so that deleted or dropped
    extensions disappear from the workspace instead of lingering as stale entries
    that break `uv lock` with 'missing pyproject.toml' errors forever. The file is
    only written when the list changes, so a normal startup leaves it untouched.
    """
    members = sorted(members)
    current_members = (
        pyproject_toml_data.get("tool", {}).get("uv", {}).get("workspace", {})
    ).get("members")
    if current_members is not None and list(current_members) == members:
        return

    members_array = tomlkit.array()
    members_array.multiline(True)
    for member in members:
        members_array.append(member)

    tool = pyproject_toml_data.setdefault("tool", tomlkit.table())
    uv = tool.setdefault("uv", tomlkit.table())
    workspace = uv.setdefault("workspace", tomlkit.table())
    workspace["members"] = members_array

    _write_toml_file(pyproject_toml_file, pyproject_toml_data)


def _is_attributable_uv_error(uv_output: str) -> bool:
    return any(marker in uv_output for marker in _ATTRIBUTABLE_UV_ERROR_MARKERS)


def _implicated_members(
    uv_output: str,
    name_to_member_map: dict[str, str],
    active_members: set[str],
) -> list[str]:
    """Find active members that uv's error output points at.

    Matches both the member's normalized project name (resolver conflicts name
    packages) and its folder path (parse/member errors name files), so both classes
    of failure attribute to an extension.
    """
    implicated = []
    for name, member in name_to_member_map.items():
        if member not in active_members:
            continue
        # Whole names and paths only: `acme-report` is not at fault for what uv says
        # about `acme-report-pdf`. A full stop can end the sentence.
        end = r"(?![\w-]|\.\w)"
        name_pattern = r"(?<![\w.-])" + re.escape(name).replace(r"\-", "[-_.]+") + end
        path_pattern = re.escape(member).replace("/", r"[\\/]") + end
        if re.search(name_pattern, uv_output, re.IGNORECASE) or re.search(
            path_pattern, uv_output
        ):
            implicated.append(member)
    return implicated


async def _uv_lock() -> tuple[int, str]:
    returncode, stdout, stderr = await _run_command_async(command=["uv", "lock"])
    return returncode, stdout + stderr


def _fatal(message: str, uv_output: str) -> None:
    error_text = Text(
        f"Failed to run server pre-flight checks, startup aborted. {message}:",
        style="bold red",
    )
    error_text.append(f"\n {uv_output.strip()}")
    _console.print(error_text)


async def _lock_with_degradation(
    pyproject_toml_data: tomlkit.TOMLDocument,
    pyproject_toml_file: pathlib.Path,
    name_to_member_map: dict[str, str],
    failures: list[_ExtensionSyncFailure],
) -> list[str] | None:
    """Run `uv lock`, dropping extensions that break resolution until it succeeds.

    Returns the final list of workspace members that locked successfully, or None
    on a fatal (non-attributable) failure. Every dropped extension is recorded in
    `failures` along with uv's output.

    Strategy: attempt the full member set and use uv's error output to attribute
    failures to specific members, dropping them and retrying. If an error can't be
    attributed to any member, fall back to verifying the root locks on its own and
    then re-admitting members one at a time.
    """
    member_to_name_map = {v: k for k, v in name_to_member_map.items()}
    active = set(name_to_member_map.values())

    # Phase 1: whole-set lock with attribution-based dropping. Each retry drops at
    # least one member, so this loop is bounded by the member count.
    for _ in range(len(active) + 1):
        _set_workspace_members(pyproject_toml_data, pyproject_toml_file, sorted(active))
        returncode, uv_output = await _uv_lock()
        if returncode == 0:
            return sorted(active)

        if not _is_attributable_uv_error(uv_output):
            # Transient/environmental failure (network, uv itself, root project
            # misconfiguration). Dropping extensions can't fix this - abort.
            _fatal("Could not resolve server extension dependencies via uv", uv_output)
            return None

        implicated = _implicated_members(uv_output, name_to_member_map, active)
        if not implicated:
            break  # attributable error but can't tell whose - fall back to phase 2

        detail = _truncate_detail(uv_output)
        for member in implicated:
            active.discard(member)
            failures.append(
                _ExtensionSyncFailure(
                    member=member,
                    reason="Dependency resolution failed",
                    detail=detail,
                )
            )

    # Phase 2: incremental fallback. First make sure the root project locks with no
    # members at all - if it can't, the baseline environment itself is broken.
    _set_workspace_members(pyproject_toml_data, pyproject_toml_file, [])
    returncode, uv_output = await _uv_lock()
    if returncode != 0:
        _fatal(
            "The root project failed to resolve on its own (no extensions included)",
            uv_output,
        )
        return None

    accepted: list[str] = []
    for member in sorted(active):
        _set_workspace_members(
            pyproject_toml_data, pyproject_toml_file, [*accepted, member]
        )
        returncode, uv_output = await _uv_lock()
        if returncode == 0:
            accepted.append(member)
            continue
        if not _is_attributable_uv_error(uv_output):
            _fatal("Could not resolve server extension dependencies via uv", uv_output)
            return None
        failures.append(
            _ExtensionSyncFailure(
                member=member,
                reason=(
                    "Dependency resolution failed against the accepted workspace "
                    f"(as '{member_to_name_map.get(member, member)}')"
                ),
                detail=_truncate_detail(uv_output),
            )
        )

    # The loop leaves the members list set to `accepted + [last failed member]` if
    # the final candidate failed, so reconcile it to exactly the accepted set.
    _set_workspace_members(pyproject_toml_data, pyproject_toml_file, accepted)
    returncode, uv_output = await _uv_lock()
    if returncode != 0:
        # Should be impossible - this exact set just locked incrementally
        _fatal("Could not re-lock the accepted workspace member set", uv_output)
        return None

    return accepted


def _print_failure_report(failures: list[_ExtensionSyncFailure]) -> None:
    if not failures:
        return

    _console.print(
        f"{len(failures)} extension(s) excluded from server pre-flight "
        f"dependency sync. The server will start without them\n",
        style="red",
    )
    for failure in sorted(failures, key=lambda f: f.member):
        panel = Panel(
            Text(failure.detail),
            title=Text(f"{failure.member} ({failure.reason})", style="bold white"),
            expand=False,
            style="red",
        )
        _console.print(panel)
        _console.print()


def _uv_sync_command(
    name_to_member_map: dict[str, str],
    accepted_members: list[str],
    not_installed: set[str],
) -> list[str]:
    # `uv sync` with the options the server needs: every workspace member to install,
    # and --inexact so it only adds extension dependencies and never uninstalls opt-in
    # dependency groups (docs, harness, ...) the operator synced themselves.
    if not not_installed:
        return ["uv", "sync", "--all-packages", "--inexact"]
    command = ["uv", "sync", "--inexact", "--package", _ROOT_PROJECT_NAME]
    for name, member in name_to_member_map.items():
        if member in accepted_members and name not in not_installed:
            command += ["--package", name]
    return command


async def _check_environment(sync_command: list[str]) -> tuple[bool, str]:
    """Check that the project environment has every locked package installed.

    An unchanged uv.lock says nothing about the environment: `uv run` and a plain
    `uv sync` only install the root project, so a fresh clone or worktree has a
    current lock but none of the extensions' dependencies. Returns whether it is in
    sync, and uv's output.
    """
    returncode, stdout, stderr = await _run_command_async(
        command=[*sync_command, "--check"]
    )
    return returncode == 0, stdout + stderr


def _restart_command(consortium_root_path: pathlib.Path) -> list[str]:
    # Run the entry point script by its absolute path with the original arguments, so
    # the restarted server keeps the flags it was started with and resolves relative
    # paths against the same working directory. --no-sync stops `uv run` from syncing
    # the root project again; the environment was just synced.
    uv_path = shutil.which("uv") or "uv"
    return [
        uv_path,
        "run",
        "--no-sync",
        "--project",
        str(consortium_root_path),
        "python",
        str(consortium_root_path / "consortium.py"),
        *sys.argv[1:],
    ]


async def _restart_into_server() -> NoReturn:
    _console.print("[bold]Dependencies changed, restarting server...[/]\n")
    sys.stdout.flush()
    sys.stderr.flush()
    try:
        proc = await asyncio.create_subprocess_exec(
            *_restart_command(_consortium_root_path())
        )
    except OSError as exc:
        error_text = Text("Failed to launch server process:", style="bold red")
        error_text.append(f"\n {exc}")
        _console.print(error_text)
        sys.exit(1)
    # Ignore SIGINT ourselves for the duration of the wait. The server is in the
    # same foreground process group and receives the same Ctrl-C directly, so it
    # already handles its own shutdown - we don't need to react to the signal at
    # all. (An earlier version of this tried to catch KeyboardInterrupt/CancelledError
    # around the wait and retry, but with asyncio that exception doesn't reliably
    # land inside this specific try/except; ignoring the signal outright avoids
    # depending on exactly where the interrupt would otherwise surface.)
    previous_handler = signal.signal(signal.SIGINT, signal.SIG_IGN)
    try:
        returncode = await proc.wait()
    finally:
        signal.signal(signal.SIGINT, previous_handler)
    sys.exit(returncode)  # forward the server's exit code as our own


# Before server starts up, we need to resolve all declared extension python
# dependencies against the project root. Extensions that fail validation or break
# dependency resolution are dropped from the workspace (and reported) rather than
# aborting startup - the server boots with every extension that can be satisfied.
async def _sync_extension_dependencies(
    disabled_types: Collection[ExtensionType],
) -> _ExtensionDependencySyncResult:
    if (sync_result := _check_uv_exists()) == _ExtensionDependencySyncResult.FAILURE:
        return sync_result

    consortium_root_path = _consortium_root_path()
    pyproject_toml_file = consortium_root_path / "pyproject.toml"
    extensions_path = pathlib.Path(__file__).resolve().parents[1] / "extensions"

    pyproject_toml_data = _read_toml_file(pyproject_toml_file)
    if pyproject_toml_data is None:
        return _ExtensionDependencySyncResult.FAILURE

    try:
        name_to_member_map, not_installed, failures = _discover_extensions(
            extensions_path=extensions_path,
            consortium_root_path=consortium_root_path,
            disabled_types=disabled_types,
        )
    except OSError as exc:
        # Syncing on a partial scan would drop the unreadable extensions from the
        # workspace, so stop instead.
        _fatal(message="Cannot scan the extensions directory", uv_output=str(exc))
        return _ExtensionDependencySyncResult.FAILURE

    # chdir to repository root to run uv commands against it, in case the server was
    # started from a different directory
    original_cwd = pathlib.Path.cwd()
    os.chdir(consortium_root_path)
    try:
        accepted_members = await _lock_with_degradation(
            pyproject_toml_data=pyproject_toml_data,
            pyproject_toml_file=pyproject_toml_file,
            name_to_member_map=name_to_member_map,
            failures=failures,
        )
        if accepted_members is None:
            _print_failure_report(failures)
            return _ExtensionDependencySyncResult.FAILURE

        _print_failure_report(failures)

        sync_command = _uv_sync_command(
            name_to_member_map=name_to_member_map,
            accepted_members=accepted_members,
            not_installed=not_installed,
        )
        is_synced, _ = await _check_environment(sync_command=sync_command)
        if is_synced:
            return _ExtensionDependencySyncResult.SUCCESS

        # The environment is missing locked packages: install them, then report that a
        # restart is needed so the server imports them. The actual restart happens
        # later, back in main(), once any live display (the pre-flight spinner) has
        # stopped.
        returncode, stdout, stderr = await _run_command_async(command=sync_command)
        if returncode != 0:
            # The lock already succeeded, so this is environmental (network fetch of
            # a wheel, disk) rather than an extension conflict - nothing to drop.
            _fatal("Could not install resolved dependencies via uv", stdout + stderr)
            return _ExtensionDependencySyncResult.FAILURE

        # The restarted server runs this check again, so a check that still fails
        # after a successful sync would restart it forever. Stop here instead.
        is_synced, check_output = await _check_environment(sync_command=sync_command)
        if not is_synced:
            _fatal(
                "uv still reports the environment as out of date after syncing it",
                check_output,
            )
            return _ExtensionDependencySyncResult.FAILURE

        return _ExtensionDependencySyncResult.RESTART
    finally:
        os.chdir(original_cwd)


async def main(disabled_types: Collection[ExtensionType]):
    try:
        with _console.status(
            "Server start pre-flight check: resolving extension dependencies...",
            spinner="dots",
            spinner_style="bold white",
        ):
            result = await _sync_extension_dependencies(disabled_types=disabled_types)
    except asyncio.CancelledError, KeyboardInterrupt:
        _console.print("[bold red]Interrupted, aborting startup.[/bold red]")
        sys.exit(0)

    # The `with` block above has now closed and the spinner has stopped, so it's
    # safe to launch a process that writes to the terminal directly.
    if result is _ExtensionDependencySyncResult.FAILURE:
        sys.exit(1)
    if result is _ExtensionDependencySyncResult.RESTART:
        # launch a new server process and upon that process completing, sys.exit. Also
        # disables keyboard interrupting for the wrapper process launching that new
        # server process
        await _restart_into_server()
