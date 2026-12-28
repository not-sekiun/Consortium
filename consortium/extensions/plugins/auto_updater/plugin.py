import asyncio
import contextlib
import os
import pathlib
import shutil
import sys

import aiohttp
import prompt_toolkit
from packaging.version import InvalidVersion, Version
from pydantic import ValidationError

from consortium.framework.objects.release_objects import ReleaseFileModel
from consortium.framework.plugins import BasePlugin

# `HEAD` makes GitHub serve the file from the repository's default branch, so the check
# follows whichever branch the project publishes releases on.
LATEST_RELEASE_URL = (
    "https://raw.githubusercontent.com/not-sekiun/Consortium/HEAD/data/release.json"
)
REQUEST_TIMEOUT_SECONDS = 10

# Fast-forward only: a checkout with local commits is left for the user to update by
# hand rather than merged automatically.
PULL_COMMAND = ["git", "pull", "--ff-only"]
# Inexact, like the server's dependency syncer: an exact sync would uninstall the
# packages of any opt-in dependency group (docs, harness, ...) the user installed.
INSTALL_COMMAND = ["uv", "sync", "--all-packages", "--inexact"]


def parse_release(raw: str | bytes) -> ReleaseFileModel:
    """Parses a `release.json` document.

    Raises:
        ValueError: If `raw` is not valid UTF-8 JSON or not a valid release.
    """
    return ReleaseFileModel.model_validate_json(raw)


def is_newer_release(latest: ReleaseFileModel, current: ReleaseFileModel) -> bool:
    """Whether `latest` is a later release than `current`.

    Releases are ordered by version (PEP 440, so `0.1.0a1` comes before `0.1.0`), not by
    release date, which is unset for development and pre-release builds.

    Raises:
        InvalidVersion: If either version is not a valid version.
    """
    return Version(latest.version) > Version(current.version)


def wants_update(answer: str) -> bool | None:
    """Reads the answer to the `[y/N]` update prompt.

    Returns:
        `True` for yes, `False` for no (an empty answer is no), `None` to ask again.
    """
    answer = answer.strip().lower()
    if answer in ("y", "yes"):
        return True
    if answer in ("", "n", "no"):
        return False
    return None


def _is_interactive() -> bool:
    # The prompt needs a terminal on both stdin and stdout. A detached server or one
    # whose streams are redirected or closed has neither, and asking would fail or hang.
    for stream in (sys.stdin, sys.stdout):
        if stream is None:
            return False
        try:
            if not stream.isatty():
                return False
        # A closed or otherwise unusable stream raises rather than reporting a non TTY.
        except ValueError, OSError:
            return False
    return True


def _describe(release: ReleaseFileModel) -> str:
    released = (
        release.datetime_released.isoformat()
        if release.datetime_released
        else "an unknown date"
    )
    return f"'{release.codename}' (v{release.version}) released {released}"


class Plugin(BasePlugin):
    label = "consortium.plugins.auto_updater_plugin"
    name = "Auto Updater Plugin"
    description = (
        "A plugin that checks whether a newer Consortium release has been published on "
        "the GitHub repository's default branch. If one has, the plugin offers to pull "
        "it and install its dependencies."
    )
    version = "0.1.0"
    compatible_framework_version = ">=0.1.0a1"
    authors = {"Sekiun (github.com/not-sekiun)"}
    autostart = True

    async def _get_latest_release(self) -> ReleaseFileModel | None:
        try:
            async with (
                aiohttp.ClientSession(
                    timeout=aiohttp.ClientTimeout(total=REQUEST_TIMEOUT_SECONDS)
                ) as session,
                session.get(LATEST_RELEASE_URL) as response,
            ):
                if response.status != 200:
                    await self.event_logger.failure(
                        "Failed to retrieve the latest release: GitHub answered with "
                        f"HTTP status {response.status}.",
                    )
                    return None
                # Bytes, so a body that is not valid UTF-8 is a validation error
                # rather than a decoding error.
                return parse_release(await response.read())
        except TimeoutError:
            await self.event_logger.failure(
                "Failed to retrieve the latest release: no answer within "
                f"{REQUEST_TIMEOUT_SECONDS} seconds.",
            )
        except aiohttp.ClientError as exc:
            await self.event_logger.failure(
                f"Failed to retrieve the latest release: {exc}"
            )
        except ValidationError as exc:
            await self.event_logger.failure(
                f"The published release file is not a valid release: {exc}"
            )
        return None

    async def _ask_to_update(self) -> bool:
        manual = f"`{' '.join(PULL_COMMAND)}` then `{' '.join(INSTALL_COMMAND)}`"
        if not _is_interactive():
            await self.event_logger.warning(
                "There is no interactive terminal to ask whether to update. Update "
                f"manually with {manual}.",
            )
            return False
        try:
            session = prompt_toolkit.PromptSession()
        # Some terminals pass the TTY check but cannot host a prompt (on Windows,
        # prompt_toolkit raises its own NoConsoleScreenBufferError for them).
        except Exception as exc:
            await self.event_logger.warning(
                f"Cannot ask whether to update on this terminal ({exc}). Update "
                f"manually with {manual}.",
            )
            return False
        while True:
            try:
                answer = await session.prompt_async(
                    "Update the framework automatically? [y/N]: "
                )
            # Ctrl-C and Ctrl-D (or a closed stdin) at the prompt decline the update.
            except KeyboardInterrupt, EOFError:
                return False
            if (update := wants_update(answer)) is not None:
                return update

    async def _run(self, command: list[str], cwd: pathlib.Path) -> bool:
        await self.event_logger.info(f"Running `{' '.join(command)}`...")
        try:
            process = await asyncio.create_subprocess_exec(
                *command,
                cwd=cwd,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                # Fail instead of waiting on a credential prompt nobody can see.
                env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
            )
        except OSError as exc:
            await self.event_logger.failure(f"Cannot run `{' '.join(command)}`: {exc}")
            return False
        try:
            output, _ = await process.communicate()
        except asyncio.CancelledError:
            # Never leave a half-finished pull or install running unsupervised.
            if process.returncode is None:
                # It may exit between the check and the kill.
                with contextlib.suppress(ProcessLookupError):
                    process.kill()
            await process.wait()
            raise
        if process.returncode != 0:
            await self.event_logger.failure(
                f"`{' '.join(command)}` failed with exit code {process.returncode}: "
                f"{output.decode(errors='replace').strip()}",
            )
            return False
        return True

    async def _check_for_update(self) -> None:
        latest_release = await self._get_latest_release()
        if latest_release is None:
            return
        current_release = self.services.release_service.release
        try:
            newer = is_newer_release(latest=latest_release, current=current_release)
        except InvalidVersion as exc:
            await self.event_logger.failure(f"Cannot compare release versions: {exc}")
            return
        if not newer:
            await self.event_logger.info(
                f"Already on the latest release, {_describe(current_release)}."
            )
            return

        await self.event_logger.info("New release found")
        await self.event_logger.info(f"- Current release: {_describe(current_release)}")
        await self.event_logger.info(f"- Latest release: {_describe(latest_release)}")
        # Checked before asking, so an update is never half applied: pulled but with
        # no way to install its dependencies.
        missing = [
            command[0]
            for command in (PULL_COMMAND, INSTALL_COMMAND)
            if shutil.which(command[0]) is None
        ]
        if missing:
            await self.event_logger.failure(
                f"Cannot update automatically: {', '.join(missing)} not on PATH."
            )
            return
        if not await self._ask_to_update():
            return
        project_root = self.services.paths_service.consortium_root
        if not await self._run(PULL_COMMAND, cwd=project_root):
            return
        if not await self._run(INSTALL_COMMAND, cwd=project_root):
            return
        await self.event_logger.success(
            "Updated. Restart the server (CTRL-C) to run the new release."
        )

    async def on_running(self) -> None:
        work = asyncio.create_task(self._check_for_update())
        stopped = asyncio.create_task(self.stop_event.wait())
        try:
            await asyncio.wait({work, stopped}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            stopped.cancel()
            if not work.done():
                # A stop interrupts the prompt, or the running command, which is
                # killed, so stopping the plugin or the server never waits on either.
                work.cancel()
                await asyncio.wait({work})
        if not work.cancelled():
            work.result()
