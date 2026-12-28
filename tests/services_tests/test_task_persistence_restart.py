import contextlib
import pathlib
import uuid

import httpx2
import pytest

from consortium.api.models.enums import EventLogEntryType, TaskState
from consortium.api.models.task_models import TaskModel
from consortium.framework.framework_exceptions.agent_capabilities_framework_exceptions import (
    AgentCapabilityExecutionError,
)
from consortium.framework.objects.task_objects import TaskErrorRecord
from consortium.server.database.tasks_database import (
    DEFAULT_STARTUP_RECOVERY_ERROR_MESSAGE,
)
from consortium.server.models.logging_models import LoggingConfigModel
from consortium.server.models.server_models import (
    DatabaseConfigModel,
    ExtensionsConfigModel,
    ServerConfigModel,
)
from consortium.server.server import Server
from consortium.server.server_services import ServerServices, build_server_services
from tests.database_helpers import create_test_accounts

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def _build_server(
    *,
    server_data_dir: pathlib.Path,
    database_url: str | None,
) -> tuple[Server, ServerServices]:
    services = build_server_services(
        server_config=ServerConfigModel(
            local_host="127.0.0.1",
            local_port=0,
            remote_host_whitelist=[],
            remote_host_blacklist=[],
            server_header=None,
            database=DatabaseConfigModel(url=database_url),
            # An installed extension would run for real, such as a configured webhook.
            extensions=ExtensionsConfigModel(disabled_types="all"),
        ),
        logging_config=LoggingConfigModel(
            level="WARNING",
            log_file=None,
            rotation=None,
            retention=1,
        ),
        log_color=False,
        server_data_directory=server_data_dir,
    )
    return Server(services=services), services


@contextlib.asynccontextmanager
async def _login_admin(app):
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        response = await client.post(
            "/api/login", data={"username": "admin", "password": "admin"}
        )
        assert response.status_code == 200, response.text
        client.headers["Authorization"] = f"Bearer {response.json()['access_token']}"
        yield client


async def test_tasks_and_event_logs_survive_server_restart_and_recover_pending_tasks(
    tmp_path: pathlib.Path,
):
    db_file = tmp_path / "consortium.db"
    database_url = f"sqlite+aiosqlite:///{db_file.as_posix()}"
    data_dir = tmp_path / "server_data"
    data_dir.mkdir()

    agent_a = uuid.uuid4()
    agent_b = uuid.uuid4()

    # --- Lifetime 1: persist completed and in-flight tasks, then shut down ---
    server_1, services_1 = _build_server(
        server_data_dir=data_dir,
        database_url=database_url,
    )
    server_1._prepare_app()
    await server_1._server_startup_procedure()
    try:
        assert not services_1.database_service.is_in_memory
        await create_test_accounts(services=services_1, usernames=("admin",))

        tasks_svc = services_1.tasks_service

        # 1. Completed SUCCEEDED task with multiple entries and progress snapshot.
        succeeded = await tasks_svc._create_task(
            agent_id=agent_a,
            command="download",
            arguments={"path": "/etc/hosts"},
            channels={},
        )
        await tasks_svc._mark_task_running(task_id=succeeded.task_id)
        succeeded_logger = tasks_svc.create_event_logger_for_task(
            task_id=succeeded.task_id
        )
        await succeeded_logger.info("opening file", data={"path": "/etc/hosts"})
        await succeeded_logger.update_progress(
            message="downloaded", percent_complete=100.0, data={"bytes": 256}
        )
        await tasks_svc._complete_task(
            task_id=succeeded.task_id,
            state=TaskState.SUCCEEDED,
            event_type=EventLogEntryType.SUCCESS,
            entry_message="download complete",
            entry_data={"bytes": 256},
        )

        # 2. Completed FAILED task with error details.
        failed = await tasks_svc._create_task(
            agent_id=agent_a,
            command="cat",
            arguments={"path": "/root/secret"},
            channels={},
        )
        await tasks_svc._mark_task_running(task_id=failed.task_id)
        failed_error = TaskErrorRecord.from_framework_error(
            error=AgentCapabilityExecutionError(
                agent_capability_name="cat",
                error_message="Permission denied",
                detail={"errno": 13},
            )
        )
        await tasks_svc._complete_task(
            task_id=failed.task_id,
            state=TaskState.FAILED,
            error=failed_error,
            event_type=EventLogEntryType.FAILURE,
            entry_message="Permission denied",
            entry_data={"errno": 13},
        )

        # 3. Interrupted QUEUED task (never picked up by agent before shutdown).
        queued = await tasks_svc._create_task(
            agent_id=agent_b,
            command="ping",
            arguments={},
            channels={},
        )
        queued_logger = tasks_svc.create_event_logger_for_task(task_id=queued.task_id)
        await queued_logger.info("queued before restart")

        # 4. Interrupted RUNNING task (in flight when server stopped).
        running = await tasks_svc._create_task(
            agent_id=agent_b,
            command="shell",
            arguments={"cmd": "sleep 60"},
            channels={},
        )
        await tasks_svc._mark_task_running(task_id=running.task_id)
        running_logger = tasks_svc.create_event_logger_for_task(task_id=running.task_id)
        await running_logger.info("command started")
        await running_logger.update_progress(message="running", percent_complete=35.0)
    finally:
        await server_1._server_shutdown_procedure()

    # --- Lifetime 2: fresh Server on the same DB file recovers automatically ---
    server_2, services_2 = _build_server(
        server_data_dir=data_dir,
        database_url=database_url,
    )
    app_2 = server_2._prepare_app()
    await server_2._server_startup_procedure()
    try:
        async with _login_admin(app=app_2) as client:
            list_response = await client.get("/api/tasks/all")
            assert list_response.status_code == 200
            listed = [TaskModel.model_validate(item) for item in list_response.json()]
            by_id = {item.task_id: item for item in listed}
            assert set(by_id) == {
                succeeded.task_id,
                failed.task_id,
                queued.task_id,
                running.task_id,
            }
            # Collection endpoint omits entry payloads while reporting total_count.
            assert all(item.event_log.entries == [] for item in listed)

            # Succeeded task survived with full event log and progress.
            succeeded_resp = await client.get(f"/api/tasks/{succeeded.task_id}")
            assert succeeded_resp.status_code == 200
            succeeded_model = TaskModel.model_validate(succeeded_resp.json())
            assert succeeded_model.status.state == TaskState.SUCCEEDED
            assert succeeded_model.status.error is None
            assert succeeded_model.datetime_started is not None
            assert succeeded_model.datetime_completed is not None
            assert succeeded_model.event_log.total_count == 2
            assert succeeded_model.event_log.current_progress is not None
            assert succeeded_model.event_log.current_progress.percent_complete == 100.0
            assert [
                (e.sequence, e.event_type, e.message)
                for e in succeeded_model.event_log.entries
            ] == [
                (0, EventLogEntryType.INFO, "opening file"),
                (1, EventLogEntryType.SUCCESS, "download complete"),
            ]

            # Failed task survived with its error intact.
            failed_resp = await client.get(f"/api/tasks/{failed.task_id}")
            assert failed_resp.status_code == 200
            failed_model = TaskModel.model_validate(failed_resp.json())
            assert failed_model.status.state == TaskState.FAILED
            assert failed_model.status.error is not None
            assert failed_model.status.error.detail == {"errno": 13}
            assert failed_model.event_log.total_count == 1

            # Previously QUEUED task was recovered as ERRORED with restart entry.
            queued_resp = await client.get(f"/api/tasks/{queued.task_id}")
            assert queued_resp.status_code == 200
            queued_model = TaskModel.model_validate(queued_resp.json())
            assert queued_model.status.state == TaskState.ERRORED
            assert queued_model.datetime_started is None
            assert queued_model.datetime_completed is not None
            assert queued_model.status.error is not None
            assert (
                DEFAULT_STARTUP_RECOVERY_ERROR_MESSAGE
                in queued_model.status.error.message
            )
            assert [
                (e.sequence, e.event_type, e.message)
                for e in queued_model.event_log.entries
            ] == [
                (0, EventLogEntryType.INFO, "queued before restart"),
                (1, EventLogEntryType.ERROR, DEFAULT_STARTUP_RECOVERY_ERROR_MESSAGE),
            ]

            # Previously RUNNING task was recovered as ERRORED and is now deletable.
            running_resp = await client.get(f"/api/tasks/{running.task_id}")
            assert running_resp.status_code == 200
            running_model = TaskModel.model_validate(running_resp.json())
            assert running_model.status.state == TaskState.ERRORED
            assert running_model.datetime_started is not None
            assert running_model.datetime_completed is not None
            assert running_model.status.error is not None
            assert (
                DEFAULT_STARTUP_RECOVERY_ERROR_MESSAGE
                in running_model.status.error.message
            )
            assert running_model.event_log.current_progress is not None
            assert running_model.event_log.current_progress.percent_complete == 35.0
            assert [
                (e.sequence, e.event_type, e.message)
                for e in running_model.event_log.entries
            ] == [
                (0, EventLogEntryType.INFO, "command started"),
                (1, EventLogEntryType.ERROR, DEFAULT_STARTUP_RECOVERY_ERROR_MESSAGE),
            ]

            delete_resp = await client.delete(f"/api/tasks/{running.task_id}")
            assert delete_resp.status_code == 204
            assert (await client.get(f"/api/tasks/{running.task_id}")).status_code == (
                404
            )
    finally:
        await server_2._server_shutdown_procedure()

    # --- Lifetime 3: restarting again is idempotent (no duplicate restart entries) ---
    server_3, services_3 = _build_server(
        server_data_dir=data_dir,
        database_url=database_url,
    )
    server_3._prepare_app()
    await server_3._server_startup_procedure()
    try:
        (
            reloaded_queued,
            queued_page,
        ) = await services_3.tasks_service.get_task_with_event_log_page(
            task_id=queued.task_id
        )
        assert reloaded_queued.state == TaskState.ERRORED
        assert queued_page.total_count == 2
        assert await services_3.tasks_service.find_task(task_id=running.task_id) is None
    finally:
        await server_3._server_shutdown_procedure()


async def test_in_memory_fallback_database_does_not_persist_tasks_across_restarts(
    tmp_path: pathlib.Path,
):
    data_dir = tmp_path / "in_memory_server_data"
    data_dir.mkdir()

    server_1, services_1 = _build_server(server_data_dir=data_dir, database_url=None)
    server_1._prepare_app()
    await server_1._server_startup_procedure()
    try:
        assert services_1.database_service.is_in_memory
        task = await services_1.tasks_service._create_task(
            agent_id=uuid.uuid4(),
            command="ephemeral",
            arguments={},
            channels={},
        )
        assert await services_1.tasks_service.find_task(task_id=task.task_id) == task
    finally:
        await server_1._server_shutdown_procedure()

    server_2, services_2 = _build_server(server_data_dir=data_dir, database_url=None)
    server_2._prepare_app()
    await server_2._server_startup_procedure()
    try:
        assert services_2.database_service.is_in_memory
        assert await services_2.tasks_service.get_all_tasks() == []
    finally:
        await server_2._server_shutdown_procedure()
