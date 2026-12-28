"""Records the docs' terminal demos in throwaway Docker containers. See README.md.

uv run tools/docs_demos/record.py                      record every demo
uv run tools/docs_demos/record.py listeners_workflow   record only the named ones
"""

import argparse
import concurrent.futures
import getpass
import json
import pathlib
import re
import subprocess
import sys
import threading
import time

LAB = pathlib.Path(__file__).resolve().parent
ROOT = LAB.parents[1]
DEMOS_DIRECTORY = ROOT / "docs" / "demos"

BASE_IMAGE = "consortium-docs-demos:base"
RECORDER_IMAGE = "consortium-docs-demos:rec"

# Every demo records docs/demos/<name>_demo.caster. The steps prepare the server first:
#   listener   a running listener
#   agent      a running listener, and an agent on web-01 that has checked in to it
#   new agent  web-01, which runs the agent that the demo builds as soon as it is built
#   staging    a second server that the client configuration calls staging
#   resources  /consortium/setup.txt, commands for the client to replay
#   console    a plugin that opens a channel to a shell
#   model      model.py in place of the harness's model
DEMOS: dict[str, set[str]] = {
    "aliases": set(),
    "artifacts": {"agent"},
    "assets": set(),
    "channels": {"console"},
    "disconnected_interpreter": set(),
    "first_login": set(),
    "generators_workflow": {"listener"},
    "harness_approval": {"agent", "model"},
    "help": set(),
    "home_client": {"new agent"},
    "interpreters": {"agent"},
    "listeners_workflow": set(),
    "resource_files": {"resources"},
    "switching_sessions": {"staging"},
    "tasking_agents": {"agent"},
    "template_options": set(),
}

ANSI_SEQUENCE = re.compile(
    r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[()].)"
)
# A crash, and what would give away the machine that records. The last two are in the name of
# Docker Desktop's kernel.
FORBIDDEN = ("Traceback", getpass.getuser(), "microsoft", "WSL2")

SERVER_IS_UP = "import socket; socket.create_connection(('127.0.0.1', 9999), 1).close()"


def docker(*arguments: str, stdin: bytes | None = None, check: bool = True) -> bytes:
    result = subprocess.run(["docker", *arguments], input=stdin, capture_output=True)
    if check and result.returncode:
        output = (result.stdout + result.stderr).decode(errors="replace")
        raise RuntimeError(f"docker {' '.join(arguments)} failed:\n{output}")
    return result.stdout


def build_images() -> None:
    print("Building the images...", flush=True)
    docker("build", "--quiet", "--tag", BASE_IMAGE, str(ROOT))
    docker("build", "--quiet", "--tag", RECORDER_IMAGE, str(LAB))


def check(cast: bytes) -> None:
    events = [json.loads(line) for line in cast.decode().splitlines()[1:]]
    output = ANSI_SEQUENCE.sub("", "".join(data for _, _, data in events))
    for text in FORBIDDEN:
        if re.search(rf"\b{re.escape(text)}\b", output, re.IGNORECASE):
            raise RuntimeError(f"{text!r} is in the recording")


class Lab:
    """The containers of one demo, on a network of their own without internet access."""

    def __init__(self, demo: str) -> None:
        self.network = f"docs-demo-{demo.replace('_', '-')}"
        self.containers: list[str] = []

    def __enter__(self) -> Lab:
        docker("network", "create", "--internal", self.network)
        return self

    def __exit__(self, *_: object) -> None:
        if self.containers:
            docker("rm", "--force", *self.containers, check=False)
        docker("network", "rm", self.network, check=False)

    def run(self, host: str, *arguments: str) -> None:
        container = f"{self.network}-{host}"
        self.containers.append(container)
        # fmt: off
        docker(
            "run", "--detach", "--name", container, "--hostname", host,
            "--network", self.network, "--network-alias", host, *arguments,
        )
        # fmt: on

    def execute(
        self, host: str, *command: str, stdin: bytes | None = None, detach: bool = False
    ) -> bytes:
        return docker(
            "exec",
            "--detach" if detach else "--interactive",
            f"{self.network}-{host}",
            *command,
            stdin=stdin,
        )

    def write(self, host: str, path: str, content: bytes) -> None:
        self.execute(host, "sh", "-c", f"cat > {path}", stdin=content)

    def start_server(self, host: str, *arguments: str) -> None:
        # fmt: off
        self.run(
            host, *arguments, RECORDER_IMAGE,
            "server", "--database", "--log-file", "none",
            "--disable-extensions", "event-hook",
        )
        # fmt: on
        deadline = time.monotonic() + 60
        while True:
            try:
                self.execute(host, "python", "-c", SERVER_IS_UP)
                return
            except RuntimeError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.5)

    def start_agent_host(self) -> None:
        # fmt: off
        self.run(
            "web-01", "--user", "deploy", "--workdir", "/home/deploy",
            "--entrypoint", "sleep", RECORDER_IMAGE, "infinity",
        )
        # fmt: on

    def run_agent(self, seed_command: str) -> None:
        self.execute("c2", "python", "/tmp/seed.py", seed_command, "/tmp/agent.py")
        payload = self.execute("c2", "cat", "/tmp/agent.py")
        self.write("web-01", "/tmp/agent.py", payload)
        self.execute("web-01", "python", "/tmp/agent.py", detach=True)


def record(demo: str) -> None:
    steps = DEMOS[demo]
    tape = DEMOS_DIRECTORY / f"{demo}_demo.caster"
    with Lab(demo=demo) as lab:
        if "console" in steps:
            plugin = "/consortium/consortium/extensions/plugins/docs_demo_console"
            lab.start_server("c2", "--volume", f"{LAB / 'console_plugin'}:{plugin}:ro")
        else:
            lab.start_server("c2")
        if "staging" in steps:
            lab.start_server("staging")

        config = (LAB / "client_config.yaml").read_bytes()
        lab.write("c2", "/consortium/data/client/client_config.yaml", config)
        lab.write("c2", "/tmp/seed.py", (LAB / "seed.py").read_bytes())
        if "listener" in steps:
            lab.execute("c2", "python", "/tmp/seed.py", "listener")
        if "agent" in steps:
            lab.start_agent_host()
            # Also starts the listener, as the server limits how often an account can log in.
            lab.run_agent("payload")
            lab.execute("c2", "python", "/tmp/seed.py", "agent")
        if "new agent" in steps:
            lab.start_agent_host()
            threading.Thread(target=lab.run_agent, args=["built"]).start()
        if "resources" in steps:
            lab.execute("c2", "python", "/tmp/seed.py", "resources")
        if "model" in steps:
            config = (LAB / "harness_config.yaml").read_bytes()
            lab.write("c2", "/tmp/harness_config.yaml", config)
            lab.write("c2", "/tmp/model.py", (LAB / "model.py").read_bytes())
            lab.execute("c2", "python", "/tmp/model.py", detach=True)

        lab.write("c2", "/tmp/caster.py", (LAB / "caster.py").read_bytes())
        lab.write("c2", "/tmp/demo.caster", tape.read_bytes())
        lab.execute("c2", "python", "/tmp/caster.py", "/tmp/demo.caster")
        # The caster names the recording after the tape.
        cast = lab.execute("c2", "cat", "/tmp/demo.cast")
        check(cast=cast)
        tape.with_suffix(".cast").write_bytes(cast)


def main() -> int:
    parser = argparse.ArgumentParser(description="Record the docs' terminal demos.")
    parser.add_argument("demos", nargs="*", metavar="demo", help=", ".join(DEMOS))
    parser.add_argument(
        "--no-build",
        action="store_true",
        help="use the images of the last run, when only a tape has changed",
    )
    arguments = parser.parse_args()
    if unknown := set(arguments.demos) - set(DEMOS):
        parser.error(f"unknown demos: {', '.join(sorted(unknown))}")

    if not arguments.no_build:
        build_images()
    failed = False
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as executor:
        futures = {
            executor.submit(record, demo): demo for demo in arguments.demos or DEMOS
        }
        for future in concurrent.futures.as_completed(futures):
            if error := future.exception():
                failed = True
                print(
                    f"{futures[future]}: failed\n{error}", file=sys.stderr, flush=True
                )
            else:
                print(f"{futures[future]}: recorded", flush=True)
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
