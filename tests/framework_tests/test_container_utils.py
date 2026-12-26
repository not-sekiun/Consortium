import asyncio
import sys

import pytest

from consortium.framework.utils import container_utils
from consortium.framework.utils.container_utils import build_artifact_in_container
from consortium.framework.utils.shell_utils import run_command

pytestmark = pytest.mark.anyio

# Stands in for the docker client: it writes the artifact and takes a moment to remove
# the container.
_DOCKER = """
import pathlib, sys, time
folder = pathlib.Path(__file__).parent
if sys.argv[1] == "cp":
    pathlib.Path(sys.argv[3]).write_text("artifact")
elif sys.argv[1] == "rm":
    (folder / "removal_started").touch()
    time.sleep(0.5)
    (folder / "removed").touch()
"""


@pytest.fixture
def docker_folder(tmp_path, monkeypatch):
    script = tmp_path / "docker" / "docker.py"
    script.parent.mkdir()
    script.write_text(_DOCKER, encoding="utf-8")

    async def run_stand_in(_docker, *arguments):
        return await run_command(sys.executable, str(script), *arguments)

    # Not through PATH: Windows would not find a script there, only a real docker.exe.
    monkeypatch.setattr(container_utils, "run_command", run_stand_in)
    return script.parent


@pytest.mark.parametrize("cancels", [1, 2])
async def test_a_cancel_during_the_removal_leaves_no_container_and_no_artifact(
    docker_folder, tmp_path, cancels
):
    output_directory = tmp_path / "output"
    output_directory.mkdir()
    build = asyncio.create_task(
        build_artifact_in_container(
            image_tag="builder",
            command=["build"],
            artifact_path="/out/agent",
            output_directory=output_directory,
        )
    )
    async with asyncio.timeout(20):
        while not (docker_folder / "removal_started").exists():
            await asyncio.sleep(0.01)
    assert list(output_directory.iterdir())
    for _ in range(cancels):
        build.cancel()
        # Lets the build get to its wait for the removal.
        await asyncio.sleep(0.05)
    with pytest.raises(asyncio.CancelledError):
        await build
    assert not list(output_directory.iterdir())

    # The removal outlives a build that is cancelled twice.
    if cancels == 2:
        async with asyncio.timeout(20):
            while not (docker_folder / "removed").exists():
                await asyncio.sleep(0.01)
    assert (docker_folder / "removed").exists()
