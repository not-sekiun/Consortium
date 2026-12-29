import asyncio
import base64
import pathlib
import shutil
import tempfile

import python_minifier

from consortium.framework.agents import (
    BaseAgentGenerator,
    BaseAgentGeneratorBuildStep,
)
from consortium.framework.signal_exceptions import (
    AgentGeneratorBuildStepRuntimeError,
    AgentGeneratorStartError,
)

from .agent_source.assembler import ALL_CAPABILITIES, assemble_agent_source


class BuildAgent(BaseAgentGeneratorBuildStep):
    name = "Build Agent"
    description = (
        "Build and export the agent as a Python script, oneliner command, or "
        "self-extracting PyInstaller executable."
    )

    async def build(self, parameters: dict) -> None:
        raw_capabilities = parameters.get("capabilities")
        if isinstance(raw_capabilities, dict):
            enabled_capabilities = [
                name for name in ALL_CAPABILITIES if raw_capabilities.get(name, False)
            ]
        else:
            enabled_capabilities = list(ALL_CAPABILITIES)

        template_source_code = assemble_agent_source(
            agent_source_dir=self.root_directory / "agent_source",
            enabled_capabilities=enabled_capabilities,
        )

        replacements = {
            'TRANSPORT = "http"': f"TRANSPORT = {repr(parameters.get('transport', 'http'))}",
            'REMOTE_HOST = "127.0.0.1"': f"REMOTE_HOST = {repr(parameters['remote_host'])}",
            "REMOTE_PORT = 1337": f"REMOTE_PORT = {repr(parameters['remote_port'])}",
            "SLEEP_TIME = 1.0": f"SLEEP_TIME = {repr(parameters['sleep_time'])}",
            "SLEEP_TIME_JITTER = 0.5": f"SLEEP_TIME_JITTER = {repr(parameters['sleep_time_jitter'])}",
            'TASKS_URL_PATHS = ["/tasks"]': f"TASKS_URL_PATHS = {repr(parameters['tasks_url_paths'])}",
            'RESULTS_URL_PATHS = ["/results"]': f"RESULTS_URL_PATHS = {repr(parameters['results_url_paths'])}",
            'REGISTRATION_URL_PATHS = ["/register"]': f"REGISTRATION_URL_PATHS = {repr(parameters['registration_url_paths'])}",
            'WS_URL_PATHS = ["/ws"]': f"WS_URL_PATHS = {repr(parameters.get('ws_url_paths', ['/ws']))}",
            'EXTRA_HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:146.0)"}': f"EXTRA_HEADERS = {repr(parameters['extra_headers'])}",
        }
        lines = [
            replacements.get(line, line) for line in template_source_code.splitlines()
        ]
        # Strip debugging code (logging output and imports) if debug is not enabled
        if not parameters["debug"]:
            lines = [line for line in lines if not line.rstrip().endswith("# DEBUG")]
        source_code = "\n".join(lines)

        if parameters["minify"]:
            source_code = python_minifier.minify(source_code)

        if parameters["format"] == "script":
            await self.services.agent_templates_payloads.create_file(
                build_parameters=parameters,
                content=source_code,
                name=f"{parameters['filename']}.py",
            )
        elif parameters["format"] == "executable":
            with tempfile.TemporaryDirectory() as temp_dir:
                temp_path = pathlib.Path(temp_dir)
                agent_source_path = temp_path / "agent.py"
                agent_source_path.write_text(source_code, encoding="utf-8")

                process = await asyncio.create_subprocess_exec(
                    "pyinstaller",
                    "--onefile",
                    "--windowed",
                    "--distpath",
                    str(temp_path / "dist"),
                    "--workpath",
                    str(temp_path / "build"),
                    "--specpath",
                    str(temp_path),
                    "--name",
                    parameters["filename"],
                    str(agent_source_path),
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
                stdout, stderr = await process.communicate()

                if process.returncode != 0:
                    raise AgentGeneratorBuildStepRuntimeError(
                        f"PyInstaller failed to build the agent executable. "
                        f"Standard error output: {stderr.decode(errors='replace')}"
                    )

                dist_path = temp_path / "dist"
                exe_candidates = [p for p in dist_path.iterdir() if p.is_file()]
                if not exe_candidates:
                    raise AgentGeneratorBuildStepRuntimeError(
                        "PyInstaller completed successfully but no output file "
                        f"was found in the dist directory '{dist_path}'."
                    )
                exe_path = exe_candidates[0]

                await self.services.agent_templates_payloads.add_file(
                    build_parameters=parameters,
                    path=exe_path,
                    name=exe_path.name,
                )
        elif parameters["format"] == "oneliner":
            await self.services.agent_templates_payloads.create_file(
                build_parameters=parameters,
                content='python -c "import base64; exec(base64.b64decode('
                + repr(base64.b64encode(source_code.encode()).decode())
                + '))"',
                name=f"{parameters['filename']}.txt",
            )
        else:
            raise AgentGeneratorBuildStepRuntimeError(
                f"Unknown agent format '{parameters['format']}' specified when "
                "building the agent."
            )


class AgentGenerator(BaseAgentGenerator):
    agent_generator_build_steps = [
        BuildAgent,
    ]

    async def on_started(self) -> None:
        if (
            self.parameters["format"] == "executable"
            and shutil.which("pyinstaller") is None
        ):
            raise AgentGeneratorStartError(
                "For the `format` option set to 'executable', the `pyinstaller` "
                "tool is required to build a frozen executable of the agent, however, "
                "no such package was found on the system's path."
            )
