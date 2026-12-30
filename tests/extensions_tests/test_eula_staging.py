import asyncio
import dataclasses
import pathlib
import shutil
import socket
import subprocess
import sys
import uuid
from collections.abc import AsyncIterator
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from consortium.api.models.enums import StageSourceType, StageStatus, TaskState
from consortium.extensions.agents.consortium.eula.golang import (
    agent_generator as golang_generator_module,
)
from consortium.extensions.agents.consortium.eula.golang.agent_generator import (
    build_go_command,
)
from consortium.extensions.agents.consortium.eula.golang.agent_template import (
    AgentTemplate as GolangAgentTemplate,
)
from consortium.extensions.agents.consortium.eula.golang.staging_cradles import (
    build_stage_url as golang_build_stage_url,
    render_cradle as golang_render_cradle,
)
from consortium.extensions.agents.consortium.eula.python.agent_template import (
    AgentTemplate as PythonAgentTemplate,
)
from consortium.extensions.agents.consortium.eula.python.staging_cradles import (
    build_stage_url as python_build_stage_url,
    render_cradle as python_render_cradle,
)
from consortium.extensions.handlers.consortium.eula.agent_handler import AgentHandler
from consortium.extensions.listeners.consortium.http.listener import Listener
from consortium.framework._core.runnables import State
from consortium.framework.framework_exceptions.agent_templates_framework_exceptions import (
    AgentTemplateOptionValueValidationError,
    AgentTemplateValidatingFunctionError,
)
from consortium.server.database.engine import create_session_factory
from consortium.server.database.stages_database import StagesDatabase
from consortium.server.services.staging_service import StagingService
from tests.database_helpers import create_in_memory_test_engine
from tests.extension_services_helpers import make_extension_services
from tests.framework_tests.agents_framework_tests.conftest import running_harness
from tests.services_tests.conftest import RecordingEventsService

pytestmark = pytest.mark.anyio

_GOLANG_AGENT_SOURCE = (
    pathlib.Path(__file__).resolve().parents[2]
    / "consortium"
    / "extensions"
    / "agents"
    / "consortium"
    / "eula"
    / "golang"
    / "agent_source"
)


@pytest.fixture(scope="session")
def anyio_backend():
    return "asyncio"


def _free_local_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class _InMemoryPayloadsService:
    """Minimal disk-backed payload store implementing what StagingService and generators need."""

    def __init__(self, root: pathlib.Path) -> None:
        self._root = root
        self._root.mkdir(parents=True, exist_ok=True)
        self.payloads: dict[uuid.UUID, SimpleNamespace] = {}
        self.created: list[SimpleNamespace] = []

    def _register(
        self,
        name: str,
        path: pathlib.Path,
        payload_data: dict | None = None,
    ) -> SimpleNamespace:
        resource_id = uuid.uuid4()
        record = SimpleNamespace(
            resource_id=resource_id,
            name=name,
            path=path,
            is_directory=False,
            exists_on_disk=True,
            payload_data=payload_data or {},
        )
        self.payloads[resource_id] = record
        self.created.append(record)
        return record

    async def create_file(
        self,
        build_parameters: dict,
        content: str | bytes,
        agent_template_id: str | uuid.UUID | None = None,
        payload_data: dict | None = None,
        resource_id: str | uuid.UUID | None = None,
        name: str | None = None,
        description: str = "",
    ) -> SimpleNamespace:
        filename = name or f"{uuid.uuid4()}.bin"
        dest = self._root / f"{uuid.uuid4().hex}_{filename}"
        if isinstance(content, str):
            dest.write_text(content, encoding="utf-8")
        else:
            dest.write_bytes(content)
        return self._register(name=filename, path=dest, payload_data=payload_data)

    async def add_file(
        self,
        build_parameters: dict,
        path: pathlib.Path | str,
        agent_template_id: str | uuid.UUID | None = None,
        payload_data: dict | None = None,
        resource_id: str | uuid.UUID | None = None,
        name: str | None = None,
        description: str = "",
        copy: bool = False,
    ) -> SimpleNamespace:
        src = pathlib.Path(path)
        filename = name or src.name
        dest = self._root / f"{uuid.uuid4().hex}_{filename}"
        if copy:
            shutil.copy2(src, dest)
        else:
            shutil.move(str(src), str(dest))
        return self._register(name=filename, path=dest, payload_data=payload_data)

    def get(self, resource_id: str | uuid.UUID) -> SimpleNamespace:
        key = (
            resource_id
            if isinstance(resource_id, uuid.UUID)
            else uuid.UUID(str(resource_id))
        )
        return self.payloads[key]

    def find(self, resource_id: str | uuid.UUID) -> SimpleNamespace | None:
        key = (
            resource_id
            if isinstance(resource_id, uuid.UUID)
            else uuid.UUID(str(resource_id))
        )
        return self.payloads.get(key)


@pytest.fixture
async def stages_database() -> AsyncIterator[StagesDatabase]:
    engine = await create_in_memory_test_engine()
    try:
        yield StagesDatabase(session_factory=create_session_factory(engine=engine))
    finally:
        await engine.dispose()


def _make_staging_service(
    payloads_service: _InMemoryPayloadsService,
    stages_database: StagesDatabase,
) -> StagingService:
    return StagingService(
        events_service=RecordingEventsService(),
        payloads_service=payloads_service,
        assets_service=MagicMock(),
        listeners_service=MagicMock(),
        stages_database=stages_database,
    )


@pytest.mark.parametrize(
    "bad_parameters",
    [
        {"staging_cradle": "ruby"},
        {"staging_format": "zip"},
        {"staging_url_path_prefix": "no-leading-slash"},
        {"staging_key": ""},
        {"staging_host": ""},
        {"staging_port": -1},
        {"staging_port": 70000},
        {"staging_max_downloads": 0},
        {"staging_max_downloads": -2},
    ],
)
def test_python_template_rejects_invalid_staging_option_values(bad_parameters):
    template = PythonAgentTemplate()
    template._services = make_extension_services()

    with pytest.raises(AgentTemplateOptionValueValidationError):
        template.create_agent_generator(parameters=bad_parameters)


@pytest.mark.parametrize(
    "bad_parameters",
    [
        {"staging_cradle": "python"},
        {"staging_format": "archive"},
        {"staging_url_path_prefix": "stage"},
        {"staging_key": ""},
        {"staging_max_downloads": 0},
    ],
)
def test_golang_template_rejects_invalid_staging_option_values(bad_parameters):
    template = GolangAgentTemplate()
    template._services = make_extension_services()

    with pytest.raises(AgentTemplateOptionValueValidationError):
        template.create_agent_generator(parameters=bad_parameters)


@pytest.mark.parametrize(
    "bad_parameters",
    [
        {"enable_staging": True, "format": "oneliner"},
        {
            "enable_staging": True,
            "format": "executable",
            "staging_cradle": "python",
        },
    ],
)
def test_python_template_rejects_incompatible_staging_combinations(bad_parameters):
    template = PythonAgentTemplate()
    template._services = make_extension_services()

    with pytest.raises(AgentTemplateValidatingFunctionError):
        template.create_agent_generator(parameters=bad_parameters)


def test_build_stage_url_handles_ipv6_and_root_prefix():
    assert (
        python_build_stage_url(
            host="127.0.0.1",
            port=1337,
            url_path_prefix="/stage",
            stage_identifier="my-key",
        )
        == "http://127.0.0.1:1337/stage/my-key"
    )
    assert (
        python_build_stage_url(
            host="::1",
            port=8080,
            url_path_prefix="/",
            stage_identifier="/nested/agent.py",
        )
        == "http://[::1]:8080/nested/agent.py"
    )
    assert (
        golang_build_stage_url(
            host="::1",
            port=8443,
            url_path_prefix="/static/",
            stage_identifier="win64",
        )
        == "http://[::1]:8443/static/win64"
    )


@pytest.mark.parametrize(
    ("cradle", "staging_format", "expected_ext", "expected_snippet"),
    [
        ("python", "oneliner", ".txt", "urllib.request.urlopen"),
        ("python", "file", ".py", "def main():"),
        ("bash", "oneliner", ".txt", "curl -fsSL"),
        ("bash", "file", ".sh", "#!/usr/bin/env bash"),
        ("powershell", "oneliner", ".txt", "DownloadString"),
        ("powershell", "file", ".ps1", "$WebClient.DownloadString"),
        ("batch", "oneliner", ".txt", "curl -fsSL"),
        ("batch", "file", ".bat", "@echo off"),
    ],
)
async def test_python_generator_staging_registers_stage_and_exports_cradle(
    tmp_path, cradle, staging_format, expected_ext, expected_snippet, stages_database
):
    payloads_service = _InMemoryPayloadsService(root=tmp_path / "payloads")
    staging_service = _make_staging_service(
        payloads_service=payloads_service, stages_database=stages_database
    )

    template = PythonAgentTemplate()
    template._services = make_extension_services(
        payloads=payloads_service,
        staging=staging_service,
    )
    generator = template.create_agent_generator(
        parameters={
            "remote_host": "10.0.0.5",
            "remote_port": 4444,
            "filename": "beacon",
            "enable_staging": True,
            "staging_cradle": cradle,
            "staging_format": staging_format,
            "staging_url_path_prefix": "/assets",
            "staging_key": f"eula-{cradle}-{staging_format}",
            "staging_host": "192.0.2.9",
            "staging_port": 8080,
            "staging_max_downloads": 2,
        }
    )

    await generator.start()
    await generator.wait_until_stopped()

    assert generator.status.state is State.COMPLETED
    assert len(payloads_service.created) == 2
    staged_payload, stager_payload = payloads_service.created

    assert staged_payload.name == "beacon.py"
    assert stager_payload.name == f"beacon_stager{expected_ext}"

    stage = await staging_service.get_by_key(key=f"eula-{cradle}-{staging_format}")
    assert stage.source_type is StageSourceType.PAYLOAD
    assert stage.resource_id == staged_payload.resource_id
    assert stage.max_downloads == 2
    assert stage.status is StageStatus.ACTIVE

    expected_url = f"http://192.0.2.9:8080/assets/eula-{cradle}-{staging_format}"
    stager_content = stager_payload.path.read_text(encoding="utf-8")
    assert expected_url in stager_content
    assert expected_snippet in stager_content
    if staging_format == "oneliner":
        assert "\n" not in stager_content

    assert stager_payload.payload_data == {
        "stage_id": str(stage.stage_id),
        "stage_key": stage.key,
        "stage_url": expected_url,
        "staged_payload_id": str(staged_payload.resource_id),
        "staging_cradle": cradle,
        "staging_format": staging_format,
    }


@pytest.mark.parametrize(
    ("cradle", "staging_format", "target_os", "expected_ext", "expected_snippet"),
    [
        ("bash", "oneliner", "linux", ".txt", "chmod +x"),
        ("bash", "file", "linux", ".sh", "#!/usr/bin/env bash"),
        ("powershell", "oneliner", "windows", ".txt", "DownloadFile"),
        ("powershell", "file", "windows", ".ps1", "GetRandomFileName() + '.exe'"),
        ("batch", "oneliner", "windows", ".txt", "cmd /v:on /c"),
        ("batch", "file", "windows", ".bat", "@echo off"),
    ],
)
async def test_golang_generator_staging_registers_stage_and_exports_cradle(
    monkeypatch,
    tmp_path,
    cradle,
    staging_format,
    target_os,
    expected_ext,
    expected_snippet,
    stages_database,
):
    async def _fake_runtime_check():
        return None

    async def _fake_build_image(context_directory):
        return "consortium-builder-test"

    async def _fake_build_artifact(
        *, image_tag, command, artifact_path, output_directory, environment
    ):
        artifact = tmp_path / f"built_{uuid.uuid4().hex}"
        artifact.write_bytes(b"FAKEBIN")
        return artifact

    monkeypatch.setattr(
        golang_generator_module,
        "ensure_container_runtime_available",
        _fake_runtime_check,
    )
    monkeypatch.setattr(
        golang_generator_module, "build_container_image", _fake_build_image
    )
    monkeypatch.setattr(
        golang_generator_module, "build_artifact_in_container", _fake_build_artifact
    )

    payloads_service = _InMemoryPayloadsService(root=tmp_path / "payloads")
    staging_service = _make_staging_service(
        payloads_service=payloads_service, stages_database=stages_database
    )

    template = GolangAgentTemplate()
    template._services = make_extension_services(
        payloads=payloads_service,
        staging=staging_service,
    )
    generator = template.create_agent_generator(
        parameters={
            "remote_host": "10.0.0.7",
            "remote_port": 9000,
            "filename": "implant",
            "os": target_os,
            "arch": "amd64",
            "enable_staging": True,
            "staging_cradle": cradle,
            "staging_format": staging_format,
        }
    )

    await generator.start()
    await generator.wait_until_stopped()

    assert generator.status.state is State.COMPLETED
    assert len(payloads_service.created) == 2
    staged_payload, stager_payload = payloads_service.created

    expected_bin_name = "implant.exe" if target_os == "windows" else "implant"
    assert staged_payload.name == expected_bin_name
    assert stager_payload.name == f"implant_stager{expected_ext}"

    stages = await staging_service.get_all()
    assert len(stages) == 1
    stage = stages[0]
    assert stage.key is None
    assert stage.resource_id == staged_payload.resource_id

    expected_url = f"http://10.0.0.7:9000/stage/{stage.stage_id}"
    stager_content = stager_payload.path.read_text(encoding="utf-8")
    assert expected_url in stager_content
    assert expected_snippet in stager_content
    if staging_format == "oneliner":
        assert "\n" not in stager_content


async def test_duplicate_staging_key_fails_build_step_cleanly(
    tmp_path, stages_database
):
    payloads_service = _InMemoryPayloadsService(root=tmp_path / "payloads")
    staging_service = _make_staging_service(
        payloads_service=payloads_service, stages_database=stages_database
    )

    template = PythonAgentTemplate()
    template._services = make_extension_services(
        payloads=payloads_service,
        staging=staging_service,
    )

    first = template.create_agent_generator(
        parameters={"enable_staging": True, "staging_key": "shared-key"}
    )
    await first.start()
    await first.wait_until_stopped()
    assert first.status.state is State.COMPLETED

    second = template.create_agent_generator(
        parameters={"enable_staging": True, "staging_key": "shared-key"}
    )
    await second.start()
    await second.wait_until_stopped()
    assert second.status.state is State.ERRORED


async def test_python_eula_e2e_staging_via_http_listener(tmp_path, stages_database):
    port = _free_local_port()
    payloads_service = _InMemoryPayloadsService(root=tmp_path / "payloads")
    staging_service = _make_staging_service(
        payloads_service=payloads_service, stages_database=stages_database
    )

    template = PythonAgentTemplate()
    template._services = make_extension_services(
        payloads=payloads_service,
        staging=staging_service,
    )
    generator = template.create_agent_generator(
        parameters={
            "remote_host": "127.0.0.1",
            "remote_port": port,
            "sleep_time": 0.05,
            "sleep_time_jitter": 0.0,
            "filename": "staged_py",
            "enable_staging": True,
            "staging_cradle": "python",
            "staging_format": "file",
            "staging_key": "py-live-stage",
            "staging_max_downloads": 1,
        }
    )
    await generator.start()
    await generator.wait_until_stopped()
    assert generator.status.state is State.COMPLETED

    stager_payload = payloads_service.created[1]
    stage = await staging_service.get_by_key(key="py-live-stage")
    assert stage.download_count == 0

    db_dir = tmp_path / "db"
    db_dir.mkdir()
    async with running_harness(tmp_path=db_dir) as harness:
        for cap in AgentHandler.capabilities.values():
            harness.offer(cap)
        harness.agent_handler.agent_type = "eula_multi"

        listener = Listener(
            parameters={
                "local_host": "127.0.0.1",
                "local_port": port,
                "tasks_url_paths": ["/tasks"],
                "results_url_paths": ["/results"],
                "registration_url_paths": ["/register"],
                "enable_staging": True,
                "staging_url_path_prefixes": ["/stage"],
            }
        )
        harness.attach_listener(listener)
        listener._services = dataclasses.replace(
            listener._services,
            staging=staging_service,
        )
        await listener.start()

        proc = await asyncio.create_subprocess_exec(
            sys.executable,
            str(stager_payload.path),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            agent = await harness.wait_for_agent(count=1)
            stage = await staging_service.get(stage_id=stage.stage_id)
            assert stage.download_count == 1
            assert stage.status is StageStatus.EXHAUSTED

            pwd_task = await harness.agents_service.task(
                agent_id=agent.agent_id, command="pwd", arguments={}
            )
            done = await harness.wait_for_terminal(task_id=pwd_task.task_id)
            assert done.state is TaskState.SUCCEEDED

            kill_task = await harness.agents_service.task(
                agent_id=agent.agent_id, command="kill", arguments={}
            )
            await harness.wait_for_terminal(task_id=kill_task.task_id)
            assert await asyncio.wait_for(proc.wait(), timeout=5.0) == 0
        finally:
            if proc.returncode is None:
                proc.kill()
                await proc.wait()
            await listener.stop()


@pytest.mark.skipif(shutil.which("go") is None, reason="Go toolchain not installed")
async def test_golang_eula_e2e_staging_via_http_listener(tmp_path, stages_database):
    port = _free_local_port()
    parameters = {
        "remote_host": "127.0.0.1",
        "remote_port": port,
        "tasks_url_paths": ["/tasks"],
        "results_url_paths": ["/results"],
        "registration_url_paths": ["/register"],
        "sleep_time": 0.05,
        "sleep_time_jitter": 0.0,
        "extra_headers": {},
        "debug": False,
    }
    binary = tmp_path / (
        "eula_staged.exe" if sys.platform == "win32" else "eula_staged"
    )
    build = subprocess.run(
        build_go_command(parameters, compiler="go", output_path=str(binary)),
        cwd=str(_GOLANG_AGENT_SOURCE),
        capture_output=True,
        text=True,
        check=False,
    )
    assert build.returncode == 0, build.stderr

    payloads_service = _InMemoryPayloadsService(root=tmp_path / "payloads")
    staging_service = _make_staging_service(
        payloads_service=payloads_service, stages_database=stages_database
    )
    staged_payload = await payloads_service.add_file(
        build_parameters=parameters,
        path=binary,
        name=binary.name,
    )
    stage = await staging_service.create(
        source_type=StageSourceType.PAYLOAD,
        resource_id=staged_payload.resource_id,
        key="go-live-stage",
        max_downloads=1,
    )
    stage_url = golang_build_stage_url(
        host="127.0.0.1",
        port=port,
        url_path_prefix="/stage",
        stage_identifier=stage.key,
    )

    if sys.platform == "win32":
        cradle_script = tmp_path / "stager.bat"
        cradle_script.write_text(
            golang_render_cradle(
                cradle="batch",
                staging_format="file",
                stage_url=stage_url,
                is_windows_binary=True,
            ),
            encoding="utf-8",
        )
        exec_cmd = ["cmd", "/c", str(cradle_script)]
    else:
        cradle_script = tmp_path / "stager.sh"
        cradle_script.write_text(
            golang_render_cradle(
                cradle="bash",
                staging_format="file",
                stage_url=stage_url,
                is_windows_binary=False,
            ),
            encoding="utf-8",
        )
        exec_cmd = ["bash", str(cradle_script)]

    db_dir = tmp_path / "db"
    db_dir.mkdir()
    async with running_harness(tmp_path=db_dir) as harness:
        for cap in AgentHandler.capabilities.values():
            harness.offer(cap)
        harness.agent_handler.agent_type = "eula_multi"

        listener = Listener(
            parameters={
                "local_host": "127.0.0.1",
                "local_port": port,
                "tasks_url_paths": ["/tasks"],
                "results_url_paths": ["/results"],
                "registration_url_paths": ["/register"],
                "enable_staging": True,
                "staging_url_path_prefixes": ["/stage"],
            }
        )
        harness.attach_listener(listener)
        listener._services = dataclasses.replace(
            listener._services,
            staging=staging_service,
        )
        await listener.start()

        proc = await asyncio.create_subprocess_exec(
            *exec_cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            agent = await harness.wait_for_agent(count=1)
            stage = await staging_service.get(stage_id=stage.stage_id)
            assert stage.download_count == 1
            assert stage.status is StageStatus.EXHAUSTED

            pwd_task = await harness.agents_service.task(
                agent_id=agent.agent_id, command="pwd", arguments={}
            )
            done = await harness.wait_for_terminal(task_id=pwd_task.task_id)
            assert done.state is TaskState.SUCCEEDED

            kill_task = await harness.agents_service.task(
                agent_id=agent.agent_id, command="kill", arguments={}
            )
            await harness.wait_for_terminal(task_id=kill_task.task_id)
            assert await asyncio.wait_for(proc.wait(), timeout=10.0) == 0
        finally:
            if proc.returncode is None:
                proc.kill()
                await proc.wait()
            await listener.stop()


def test_python_render_cradle_rejects_python_for_executable():
    with pytest.raises(ValueError, match="python"):
        python_render_cradle(
            cradle="python",
            staging_format="oneliner",
            stage_url="http://127.0.0.1:1337/stage/abc",
            stage_kind="executable",
        )
