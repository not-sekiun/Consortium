from unittest.mock import MagicMock

import pytest
from fastapi import APIRouter
from pydantic import SecretStr

from consortium.api.models.enums import EventType
from consortium.server.exceptions.service_exceptions.app_service_exceptions import (
    AppConfigurationFrozenError,
    AppRegistrationConflictError,
)
from consortium.server.models.logging_models import LoggingConfigModel
from consortium.server.models.server_models import ServerConfigModel
from consortium.server.server import Server
from consortium.server.server_services import build_server_services


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
def server(tmp_path):
    services = build_server_services(
        server_config=ServerConfigModel(local_host="127.0.0.1", local_port=0),
        logging_config=LoggingConfigModel(),
        server_data_directory=tmp_path,
    )
    server = Server(
        services=services,
        in_memory_admin_username="root",
        in_memory_admin_password=SecretStr("root-secret"),
    )
    server._prepare_app()
    return server, services


@pytest.mark.anyio
async def test_routes_are_frozen_before_the_server_start_event(server):
    server, services = server
    errors = []

    def add_route_on_start(event):
        try:
            services.app_service.include_router(
                APIRouter(), owner=MagicMock(), prefix="/late"
            )
        except AppConfigurationFrozenError as exc:
            errors.append(exc)

    services.events_service.register_event_handler_to_event_type(
        event_type=EventType.START_SERVER, event_handler=add_route_on_start
    )
    try:
        await server._server_startup_procedure()
    finally:
        await server._server_shutdown_procedure()

    assert len(errors) == 1


@pytest.mark.anyio
async def test_a_route_conflict_aborts_startup_before_the_server_start_event(server):
    server, services = server
    started = []
    services.events_service.register_event_handler_to_event_type(
        event_type=EventType.START_SERVER, event_handler=started.append
    )
    router = APIRouter()
    router.add_api_route("/hello", lambda: None)
    services.app_service.include_router(router, owner=MagicMock(), prefix="/ui")
    # A route added straight onto the app after the plugin registered is only caught
    # when the routes are frozen.
    services.app_service.get_app().add_api_route("/ui/hello", lambda: None)

    try:
        with pytest.raises(AppRegistrationConflictError):
            await server._server_startup_procedure()
    finally:
        await server._server_shutdown_procedure()

    assert started == []
