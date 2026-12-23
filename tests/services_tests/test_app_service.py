import asyncio
import uuid
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Annotated
from unittest.mock import AsyncMock, MagicMock

import httpx2
import jwt
import pytest
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request, WebSocket
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import SecretStr, ValidationError
from starlette.staticfiles import StaticFiles
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from consortium.api.models.enums import State, UserPermissions
from consortium.framework.event_hooks import BaseEventHook
from consortium.server.exceptions.service_exceptions.app_service_exceptions import (
    AppConfigurationFrozenError,
    AppInvalidPathError,
    AppLifecycleError,
    AppNotPreparedError,
    AppRegistrationConflictError,
)
from consortium.server.exceptions.service_exceptions.extensions_service_exceptions import (
    ExtensionLabelNotFoundError,
    ExtensionRequiresServerRestartError,
)
from consortium.server.exceptions.service_exceptions.users_service_exceptions import (
    UserAccessTokenNotFoundError,
    UserIDNotFoundError,
)
from consortium.server.models.logging_models import LoggingConfigModel
from consortium.server.models.server_models import ServerConfigModel
from consortium.server.server import Server
from consortium.server.server_services import build_server_services
from consortium.server.services.app_service import AppService
from consortium.server.services.extension_app_service import (
    ExtensionAppService,
    ExtensionHttpAuth,
)
from consortium.server.services.extensions.extension_loader_service import (
    DiscoveredExtension,
)
from consortium.server.services.extensions.extensions_service import DiscoveryResult
from consortium.server.services.server_config_service import ServerConfigService
from consortium.server.services.websocket_tickets_service import (
    WebsocketTicketsService,
)
from consortium.server.utils import (
    JSON_WEB_TOKEN_ALGORITHMS,
    JSON_WEB_TOKEN_SECRET_KEY,
)
from tests.api_tests.mocks.mock_listener_1.listener_template import (
    ListenerTemplate as MockListenerTemplate,
)
from tests.extension_services_helpers import make_extension_services
from tests.services_tests.conftest import build_plugins_service
from tests.services_tests.mocks.paths_service import make_mock_paths_service
from tests.services_tests.mocks.plugins.mock_plugin_valid.plugin import Plugin


def _running_plugin():
    plugin = Plugin()
    plugin.status._transition_to_started()
    plugin.status._transition_to_running()
    return plugin


@pytest.fixture
def owner():
    return _running_plugin()


@pytest.fixture
def other_owner():
    plugin = Plugin()
    plugin.label = "tests.other_http_plugin"
    plugin.status._transition_to_started()
    plugin.status._transition_to_running()
    return plugin


@pytest.fixture
def server_config():
    return ServerConfigModel(
        local_host="127.0.0.1",
        local_port=0,
        remote_host_whitelist=[],
        remote_host_blacklist=[],
        server_header=None,
    )


def prepared_app_service(server_config):
    config_service = ServerConfigService(server_config=server_config)
    service = AppService(server_config_service=config_service)
    services = SimpleNamespace(
        app_service=service,
        server_config_service=config_service,
        websocket_tickets_service=WebsocketTicketsService(),
        users_service=MagicMock(),
        authorization_service=MagicMock(),
        # Every extension is loaded and running. The tests of the 503 gate swap in a
        # real extensions service.
        extensions_service=SimpleNamespace(
            get_extension_by_label=lambda label: _running_plugin()
        ),
    )
    Server(
        services=services,
        in_memory_admin_username="admin",
        in_memory_admin_password=SecretStr("admin"),
    )._prepare_app()
    return service


@pytest.fixture
def app_service(server_config):
    return prepared_app_service(server_config=server_config)


# Binds a plugin's services around `app_service`, as the server does at load.
def bind_app_service(plugin, app_service):
    services = app_service.get_app().state.services
    plugin._services = make_extension_services(
        extension_app_service=ExtensionAppService(
            extension_label=plugin.label,
            app_service=app_service,
            users_service=services.users_service,
            authorization_service=services.authorization_service,
        )
    )


def make_router(path="/hello", name="plugin_hello", operation_id=None):
    router = APIRouter()

    async def endpoint():
        return {"hello": "plugin"}

    router.add_api_route(path, endpoint, name=name, operation_id=operation_id)
    return router


def auth_headers():
    token = jwt.encode(
        {"sub": "test-access-token"},
        JSON_WEB_TOKEN_SECRET_KEY,
        algorithm=JSON_WEB_TOKEN_ALGORITHMS[0],
    )
    return {"Authorization": f"Bearer {token}"}


def make_client(app):
    return httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app), base_url="http://test"
    )


@pytest.mark.anyio
async def test_plugin_facade_and_direct_router_inclusion(app_service, owner):
    with pytest.raises(RuntimeError, match="Services have not been bound"):
        _ = owner.services
    bind_app_service(plugin=owner, app_service=app_service)
    facade = owner.services.extension_app_service
    assert facade.get_app() is app_service.get_app()
    assert "Extension App Service" in str(facade)
    assert "ExtensionAppService" in repr(facade)
    facade.include_router(router=make_router(), prefix="/plugin/")
    app_service.include_router(
        router=make_router(name="second_hello"),
        extension_label=owner.label,
        prefix="/plugin/admin",
    )
    app_service.freeze()
    async with make_client(app=facade.get_app()) as client:
        assert (await client.get("/plugin/hello")).status_code == 401
        response = await client.get("/plugin/hello", headers=auth_headers())
        assert response.json() == {"hello": "plugin"}
        assert (
            await client.get("/plugin/admin/hello", headers=auth_headers())
        ).status_code == 200
    assert app_service.has_registrations(extension_label=owner.label)


@pytest.mark.anyio
async def test_public_static_files_do_not_exempt_api_or_similar_prefix(
    app_service, owner, tmp_path
):
    (tmp_path / "index.html").write_text("<h1>Plugin UI</h1>")
    bind_app_service(plugin=owner, app_service=app_service)
    owner.services.extension_app_service.mount(
        path="/ui/", app=StaticFiles(directory=tmp_path, html=True), auth="public"
    )
    app_service.freeze()
    async with make_client(app=app_service.get_app()) as client:
        response = await client.get("/ui/index.html")
        assert response.status_code == 200
        assert response.text == "<h1>Plugin UI</h1>"
        assert (await client.get("/api/server/release")).status_code == 401
        assert (await client.get("/uikit/index.html")).status_code == 401
        response = await client.get("/ui")
        assert response.status_code == 307
        assert response.headers["location"] == "http://test/ui/"


# The longest registered path answers every request under it, with its own `auth` policy,
# even one it has no route for.
@pytest.mark.anyio
@pytest.mark.parametrize("narrow_kind", ["router", "mount"])
@pytest.mark.parametrize("narrow_first", [True, False])
@pytest.mark.parametrize("auth", ["public", "application"])
async def test_longest_registered_path_wins_whatever_the_order(
    app_service, owner, narrow_kind, narrow_first, auth
):
    broad = FastAPI()

    @broad.api_route("/{path:path}", methods=["GET", "POST"])
    async def broad_endpoint(path: str):
        return {"source": "broad"}

    def register_narrow():
        if narrow_kind == "router":
            app_service.include_router(
                router=make_router(), extension_label=owner.label, prefix="/ui/admin"
            )
        else:
            narrow = FastAPI()
            narrow.include_router(router=make_router())
            app_service.mount(path="/ui/admin", app=narrow, extension_label=owner.label)

    if narrow_first:
        register_narrow()
    app_service.mount(path="/ui", app=broad, extension_label=owner.label, auth=auth)
    if not narrow_first:
        register_narrow()
    app_service.freeze()

    async with make_client(app=app_service.get_app()) as client:
        assert (await client.get("/ui/admin/hello")).status_code == 401
        response = await client.get("/ui/admin/hello", headers=auth_headers())
        assert response.json() == {"hello": "plugin"}
        for method, path, status in (
            ("POST", "/ui/admin/hello", 405),
            ("GET", "/ui/admin/missing", 404),
        ):
            assert (await client.request(method, path)).status_code == 401
            response = await client.request(method, path, headers=auth_headers())
            assert response.status_code == status
        for path in ("/ui/index.html", "/ui/administrator"):
            assert (await client.get(path)).json() == {"source": "broad"}


# Serves a websocket that sends a greeting at `/plugin/ws`.
def register_websocket(app_service, plugin, kind, auth="required"):
    router = APIRouter()

    @router.websocket("/ws")
    async def websocket_endpoint(websocket: WebSocket):
        await websocket.accept()
        await websocket.send_text("hello")
        await websocket.close()

    if kind == "router":
        app_service.include_router(
            router=router, extension_label=plugin.label, prefix="/plugin"
        )
    else:
        child = FastAPI()
        child.include_router(router)
        app_service.mount(
            path="/plugin", app=child, extension_label=plugin.label, auth=auth
        )
    app_service.freeze()


def websocket_connects(app_service, url):
    try:
        with TestClient(app_service.get_app()).websocket_connect(url) as websocket:
            return websocket.receive_text() == "hello"
    except WebSocketDisconnect:
        return False


@pytest.mark.parametrize("kind", ["router", "mount"])
def test_required_auth_needs_a_ticket_for_a_websocket(app_service, owner, kind):
    services = app_service.get_app().state.services
    live_user_id, ended_user_id = str(uuid.uuid4()), str(uuid.uuid4())

    def get_user_by_user_id(user_id):
        if user_id != live_user_id:
            raise UserIDNotFoundError(user_id=user_id)

    services.users_service.get_user_by_user_id.side_effect = get_user_by_user_id
    issue_ticket = services.websocket_tickets_service.issue_ticket
    register_websocket(app_service=app_service, plugin=owner, kind=kind)

    assert not websocket_connects(app_service=app_service, url="/plugin/ws")
    assert not websocket_connects(
        app_service=app_service, url="/plugin/ws?ticket=unknown"
    )
    ended_ticket = issue_ticket(user_id=ended_user_id)
    assert not websocket_connects(
        app_service=app_service, url=f"/plugin/ws?ticket={ended_ticket}"
    )

    ticket = issue_ticket(user_id=live_user_id)
    assert websocket_connects(
        app_service=app_service, url=f"/plugin/ws?ticket={ticket}"
    )
    assert not websocket_connects(
        app_service=app_service, url=f"/plugin/ws?ticket={ticket}"
    )


@pytest.mark.parametrize("auth", ["public", "application"])
def test_other_auth_policies_need_no_ticket_for_a_websocket(app_service, owner, auth):
    register_websocket(app_service=app_service, plugin=owner, kind="mount", auth=auth)

    assert websocket_connects(app_service=app_service, url="/plugin/ws")


def test_a_websocket_is_refused_while_its_plugin_is_not_running(app_service):
    plugin = Plugin()
    app_service.get_app().state.services.extensions_service = SimpleNamespace(
        get_extension_by_label=lambda label: plugin
    )
    register_websocket(
        app_service=app_service, plugin=plugin, kind="mount", auth="public"
    )

    assert not websocket_connects(app_service=app_service, url="/plugin/ws")
    plugin.status._transition_to_started()
    plugin.status._transition_to_running()
    assert websocket_connects(app_service=app_service, url="/plugin/ws")


# An endpoint that crashes answers with the standard error body, like the server's API.
@pytest.mark.anyio
async def test_an_unhandled_router_error_is_a_standard_500(app_service, owner):
    router = APIRouter()

    @router.get("/crash")
    async def crash():
        raise ValueError("internal secret detail")

    app_service.include_router(
        router=router, extension_label=owner.label, prefix="/plugin"
    )
    app_service.freeze()

    async with make_client(app=app_service.get_app()) as client:
        response = await client.get("/plugin/crash", headers=auth_headers())

    assert response.status_code == 500
    assert response.json()["error"]["code"] == "INTERNAL_SERVER_ERROR"
    assert "internal secret detail" not in response.text


@pytest.mark.anyio
async def test_application_auth_preserves_mounted_challenge(app_service, owner):
    child = FastAPI()

    @child.get("/private")
    async def private(request: Request):
        if request.headers.get("x-app-token") != "secret":
            raise HTTPException(401, "App token required", {"WWW-Authenticate": "App"})
        return {"authorized": True}

    app_service.mount(
        path="/application", app=child, extension_label=owner.label, auth="application"
    )
    app_service.freeze()
    async with make_client(app=app_service.get_app()) as client:
        response = await client.get("/application/private")
        assert response.status_code == 401
        assert response.headers["www-authenticate"] == "App"
        assert response.json() == {"detail": "App token required"}
        assert (
            await client.get("/application/private", headers={"X-App-Token": "secret"})
        ).json() == {"authorized": True}


@pytest.mark.anyio
async def test_required_mount_auth(app_service, owner):
    child = FastAPI()
    child.include_router(router=make_router())
    app_service.mount(path="/private", app=child, extension_label=owner.label)
    app_service.freeze()
    async with make_client(app=app_service.get_app()) as client:
        assert (await client.get("/private/hello")).status_code == 401
        response = await client.get("/private/hello", headers=auth_headers())
        assert response.status_code == 200
        assert response.json() == {"hello": "plugin"}


@pytest.mark.anyio
@pytest.mark.parametrize("auth", ["public", "application"])
@pytest.mark.parametrize("restriction", ["whitelist", "blacklist", "shutdown"])
async def test_mount_auth_does_not_skip_host_or_shutdown_guards(
    server_config, owner, auth, restriction
):
    if restriction == "whitelist":
        server_config = server_config.model_copy(
            update={"remote_host_whitelist": ("192.0.2.1",)}
        )
    elif restriction == "blacklist":
        server_config = server_config.model_copy(
            update={"remote_host_blacklist": ("127.0.0.1",)}
        )
    app_service = prepared_app_service(server_config=server_config)
    child = FastAPI()
    child.include_router(router=make_router())
    app_service.mount(path="/ui", app=child, extension_label=owner.label, auth=auth)
    app_service.freeze()
    if restriction == "shutdown":
        app_service.mark_shutting_down()
    async with make_client(app=app_service.get_app()) as client:
        response = await client.get("/ui/hello")
        assert response.status_code == (503 if restriction == "shutdown" else 403)


@pytest.mark.parametrize(
    ("restriction", "allowed_host", "refused_host"),
    [
        ({"remote_host_whitelist": ("192.0.2.1",)}, "192.0.2.1", "192.0.2.2"),
        ({"remote_host_blacklist": ("192.0.2.1",)}, "192.0.2.2", "192.0.2.1"),
    ],
    ids=["whitelist", "blacklist"],
)
def test_host_lists_apply_to_websockets(
    server_config, owner, restriction, allowed_host, refused_host
):
    app_service = prepared_app_service(
        server_config=server_config.model_copy(update=restriction)
    )
    child = FastAPI()
    connected = []

    @child.websocket("/ws")
    async def websocket_endpoint(websocket: WebSocket):
        connected.append(websocket.client.host)
        await websocket.accept()
        await websocket.send_text("hello")
        await websocket.close()

    app_service.mount(path="/ui", app=child, extension_label=owner.label, auth="public")
    app_service.freeze()
    app = app_service.get_app()

    with TestClient(app, client=(allowed_host, 50000)).websocket_connect(
        "/ui/ws"
    ) as websocket:
        assert websocket.receive_text() == "hello"
    with (
        pytest.raises(WebSocketDisconnect),
        TestClient(app, client=(refused_host, 50000)).websocket_connect("/ui/ws"),
    ):
        pass

    assert connected == [allowed_host]


@pytest.mark.anyio
async def test_explicit_mounted_lifespans_order_and_arguments(app_service, owner):
    events = []
    children = [FastAPI(), FastAPI()]

    def make_lifespan(index):
        @asynccontextmanager
        async def lifespan(app):
            assert app is children[index]
            events.append(f"enter {index}")
            try:
                yield
            finally:
                events.append(f"exit {index}")

        return lifespan

    for index, child in enumerate(children):
        app_service.mount(
            path=f"/child{index}",
            app=child,
            extension_label=owner.label,
            lifespan=make_lifespan(index=index),
        )
    app_service.freeze()
    app = app_service.get_app()
    async with app.router.lifespan_context(app):
        assert events == ["enter 0", "enter 1"]
    assert events == ["enter 0", "enter 1", "exit 1", "exit 0"]


@pytest.mark.anyio
async def test_lifespan_failure_unwinds_entered_contexts(app_service, owner):
    events = []

    @asynccontextmanager
    async def first(app):
        events.append("enter first")
        try:
            yield
        finally:
            events.append("exit first")

    @asynccontextmanager
    async def failing(app):
        events.append("enter failing")
        raise RuntimeError("lifespan boom")
        yield

    app_service.mount(
        path="/first", app=FastAPI(), extension_label=owner.label, lifespan=first
    )
    app_service.mount(
        path="/failing", app=FastAPI(), extension_label=owner.label, lifespan=failing
    )
    app_service.mount(
        path="/never", app=FastAPI(), extension_label=owner.label, lifespan=first
    )
    app_service.freeze()
    app = app_service.get_app()
    with pytest.raises(AppLifecycleError, match="lifespan boom") as raised:
        async with app.router.lifespan_context(app):
            pytest.fail("Startup must fail")
    assert isinstance(raised.value.__cause__, RuntimeError)
    assert events == ["enter first", "enter failing", "exit first"]


@pytest.mark.anyio
async def test_lifespan_does_not_wrap_caller_exceptions(app_service, owner):
    events = []

    @asynccontextmanager
    async def child_lifespan(app):
        events.append("enter")
        try:
            yield
        finally:
            events.append("exit")

    app_service.mount(
        path="/child",
        app=FastAPI(),
        extension_label=owner.label,
        lifespan=child_lifespan,
    )
    app_service.freeze()
    app = app_service.get_app()
    with pytest.raises(ValueError, match="caller boom"):
        async with app.router.lifespan_context(app):
            raise ValueError("caller boom")
    assert events == ["enter", "exit"]


@pytest.mark.anyio
async def test_native_middleware_before_freeze(app_service, owner):
    app = app_service.get_app()

    @app.middleware("http")
    async def custom_header(request, call_next):
        response = await call_next(request)
        response.headers["X-Plugin"] = "active"
        return response

    app_service.include_router(
        router=make_router(), extension_label=owner.label, prefix="/plugin"
    )
    app_service.freeze()
    async with make_client(app=app) as client:
        response = await client.get("/plugin/hello", headers=auth_headers())
        assert response.headers["x-plugin"] == "active"


@pytest.mark.parametrize("method", ["include_router", "mount"])
def test_registration_requires_prepared_and_unfrozen_app(
    app_service, owner, method, server_config
):
    def register(service):
        if method == "include_router":
            service.include_router(
                router=make_router(), extension_label=owner.label, prefix="/plugin"
            )
        else:
            service.mount(path="/plugin", app=FastAPI(), extension_label=owner.label)

    with pytest.raises(AppNotPreparedError):
        register(
            service=AppService(
                server_config_service=ServerConfigService(server_config=server_config)
            )
        )
    with pytest.raises(AppNotPreparedError):
        AppService(
            server_config_service=ServerConfigService(server_config=server_config)
        ).get_app()
    app_service.freeze()
    with pytest.raises(AppConfigurationFrozenError, match="server restart"):
        register(service=app_service)
    assert not app_service.has_registrations(extension_label=owner.label)


@pytest.mark.parametrize("method", ["include_router", "mount"])
@pytest.mark.parametrize(
    "path",
    [
        "",
        "relative",
        "/",
        "/api",
        "/api/extra",
        "/docs/",
        "/docs/extra",
        "/redoc",
        "/redoc/extra",
        "/openapi.json",
        "/openapi.json/extra",
        "//bad",
        "/ui/../api",
        "/ui?public=true",
        "/ui/{path:path}",
    ],
)
def test_invalid_and_reserved_namespaces_are_atomic(app_service, owner, method, path):
    app = app_service.get_app()
    routes = list(app.routes)
    with pytest.raises(AppInvalidPathError):
        if method == "include_router":
            app_service.include_router(
                router=make_router(), extension_label=owner.label, prefix=path
            )
        else:
            app_service.mount(
                path=path, app=FastAPI(), extension_label=owner.label, auth="public"
            )
    assert app.routes == routes
    assert not app_service.has_registrations(extension_label=owner.label)
    assert app_service.get_registration_for_path(path=path) is None


@pytest.mark.parametrize("first_kind", ["router", "mount"])
@pytest.mark.parametrize("second_kind", ["router", "mount"])
def test_segment_aware_cross_owner_overlap(
    app_service, owner, other_owner, first_kind, second_kind
):
    def register(kind, path, plugin):
        if kind == "router":
            app_service.include_router(
                router=make_router(name=f"hello_{uuid.uuid4().hex}"),
                extension_label=plugin.label,
                prefix=path,
            )
        else:
            app_service.mount(path=path, app=FastAPI(), extension_label=plugin.label)

    register(kind=first_kind, path="/ui", plugin=owner)
    register(kind=second_kind, path="/uikit", plugin=other_owner)
    with pytest.raises(AppRegistrationConflictError) as raised:
        register(kind=second_kind, path="/ui/admin", plugin=other_owner)
    assert owner.label in str(raised.value)
    assert other_owner.label in str(raised.value)
    with pytest.raises(AppRegistrationConflictError):
        register(kind=second_kind, path="/ui", plugin=other_owner)
    app_service.freeze()


@pytest.mark.parametrize("first_kind", ["router", "mount"])
@pytest.mark.parametrize("second_kind", ["router", "mount"])
def test_same_owner_can_nest_paths_but_not_register_one_twice(
    app_service, owner, first_kind, second_kind
):
    def register(kind, path, name):
        if kind == "router":
            app_service.include_router(
                router=make_router(path=f"/{name}", name=name),
                extension_label=owner.label,
                prefix=path,
            )
        else:
            app_service.mount(path=path, app=FastAPI(), extension_label=owner.label)

    register(kind=first_kind, path="/ui", name="first")
    register(kind=second_kind, path="/ui/assets", name="nested")
    registered = app_service.get_registration_for_path(path="/ui")
    with pytest.raises(AppRegistrationConflictError):
        register(kind=second_kind, path="/ui/", name="second")
    assert app_service.get_registration_for_path(path="/ui") is registered
    app_service.freeze()


@pytest.mark.parametrize("same_owner", [False, True])
@pytest.mark.parametrize("duplicate", ["route", "operation_id"])
def test_duplicate_routes_and_operation_ids_name_both_owners(
    app_service, owner, other_owner, duplicate, same_owner
):
    if same_owner:
        other_owner = owner
    app_service.include_router(
        router=make_router(operation_id="unique_plugin_operation"),
        extension_label=owner.label,
        prefix="/ui",
    )
    routes = list(app_service.get_app().routes)
    with pytest.raises(AppRegistrationConflictError) as raised:
        app_service.include_router(
            router=make_router(
                name="second_route",
                operation_id="unique_plugin_operation"
                if duplicate == "operation_id"
                else None,
            ),
            extension_label=other_owner.label,
            prefix="/second" if duplicate == "operation_id" else "/ui",
        )
    assert owner.label in str(raised.value)
    assert other_owner.label in str(raised.value)
    assert app_service.get_app().routes == routes
    if not same_owner:
        assert not app_service.has_registrations(extension_label=other_owner.label)


@pytest.mark.parametrize("duplicate", ["route", "operation_id"])
def test_freeze_revalidates_native_app_modifications(app_service, owner, duplicate):
    app_service.include_router(
        router=make_router(operation_id="plugin_operation"),
        extension_label=owner.label,
        prefix="/ui",
    )
    app = app_service.get_app()
    app.add_api_route(
        "/ui/hello" if duplicate == "route" else "/native",
        lambda: None,
        operation_id="plugin_operation" if duplicate == "operation_id" else "native",
    )
    with pytest.raises(AppRegistrationConflictError) as raised:
        app_service.freeze()
    assert owner.label in str(raised.value)
    assert "framework/application" in str(raised.value)


def test_unrelated_registration_is_not_blamed_for_earlier_native_app_conflict(
    app_service, owner, other_owner
):
    app_service.include_router(
        router=make_router(operation_id="plugin_operation"),
        extension_label=owner.label,
        prefix="/ui",
    )
    app_service.get_app().add_api_route(
        "/ui/hello", lambda: None, operation_id="native"
    )
    # An unrelated plugin registering on its own namespace should not fail on
    # `owner`'s pre-existing native-app conflict; `freeze()` catches that conflict.
    app_service.mount(path="/other", app=FastAPI(), extension_label=other_owner.label)
    with pytest.raises(AppRegistrationConflictError) as raised:
        app_service.freeze()
    assert owner.label in str(raised.value)
    assert "framework/application" in str(raised.value)


def test_openapi_regeneration_and_mounted_schema_independence(app_service, owner):
    app = app_service.get_app()
    initial = app.openapi()
    app_service.include_router(
        router=make_router(), extension_label=owner.label, prefix="/ui"
    )
    child = FastAPI()
    child.include_router(router=make_router(path="/independent", name="independent"))
    app_service.mount(path="/child", app=child, extension_label=owner.label)
    assert "/ui/hello" not in app.openapi()["paths"]
    app_service.freeze()
    routes_after_freeze = list(app.routes)
    app_service.freeze()
    assert app.routes == routes_after_freeze
    for _ in range(2):
        schema = app.openapi()
        assert schema is not initial
        assert "422" not in schema["paths"]["/api/login"]["post"]["responses"]
        assert schema["paths"]["/ui/hello"]["get"]["operationId"] == "plugin_hello"
        assert "/child/independent" not in schema["paths"]
        errors = [
            model
            for name, model in schema["components"]["schemas"].items()
            if "ErrorModel" in name and "examples" in model
        ]
        assert errors
        for model in errors:
            for example in model["examples"]:
                assert "detail" in example["error"]
                assert list(example["error"])[-1] == "detail"
        assert app.openapi() is schema
        app.openapi_schema = None
    assert "/independent" in child.openapi()["paths"]


@pytest.mark.anyio
@pytest.mark.parametrize(
    "status,expected_code",
    [
        (400, "BAD_REQUEST_ERROR"),
        (401, "HTTP_ERROR"),
        (403, "FORBIDDEN_ERROR"),
        (404, "NOT_FOUND_ERROR"),
        (405, "METHOD_NOT_ALLOWED_ERROR"),
        (409, "CONFLICT_ERROR"),
        (415, "UNSUPPORTED_MEDIA_TYPE_ERROR"),
        (418, "HTTP_ERROR"),
        (422, "UNPROCESSABLE_ENTITY_ERROR"),
        (429, "TOO_MANY_REQUESTS_ERROR"),
        (500, "INTERNAL_SERVER_ERROR"),
        (503, "SERVICE_UNAVAILABLE_ERROR"),
    ],
)
async def test_http_exception_fallback_and_existing_mappings(
    app_service, owner, status, expected_code
):
    router = APIRouter()

    @router.get("/error")
    async def error():
        raise HTTPException(status, "internal secret detail", {"X-Error": "custom"})

    app_service.include_router(
        router=router, extension_label=owner.label, prefix="/plugin"
    )
    app_service.freeze()
    async with make_client(app=app_service.get_app()) as client:
        response = await client.get("/plugin/error", headers=auth_headers())
        assert response.status_code == status
        assert response.headers["x-error"] == "custom"
        body = response.json()
        assert body["error"]["code"] == expected_code
        assert body["error"]["detail"] is None
        assert "internal secret detail" not in body["error"]["message"]
        response = await client.post("/api/login", data={})
        assert response.status_code == 401
        assert response.content == b""
        # A method error on login reaches the HTTPException handler before validation.
        response = await client.get("/api/login", headers=auth_headers())
        assert response.status_code == 405


@pytest.mark.anyio
async def test_localhost_documentation_needs_no_token_but_keeps_its_method_guard(
    app_service,
):
    async with make_client(app=app_service.get_app()) as client:
        assert (await client.get("/docs")).status_code == 200
        assert (await client.post("/docs")).status_code == 405


@pytest.mark.anyio
async def test_mounted_streaming_is_incremental_and_intact(app_service, owner):
    child = FastAPI()
    release = asyncio.Event()
    first_sent = asyncio.Event()

    @child.get("/stream")
    async def stream():
        async def chunks():
            yield b"first\x00"
            await release.wait()
            yield b"second\xff"

        return StreamingResponse(chunks(), media_type="application/octet-stream")

    app_service.mount(
        path="/streaming", app=child, extension_label=owner.label, auth="public"
    )
    app_service.freeze()
    app = app_service.get_app()
    messages = []
    waiting = asyncio.Event()

    async def receive():
        await waiting.wait()
        return {"type": "http.disconnect"}

    async def send(message):
        messages.append(message)
        if message["type"] == "http.response.body" and message.get("body"):
            first_sent.set()

    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.4"},
        "method": "GET",
        "scheme": "http",
        "path": "/streaming/stream",
        "raw_path": b"/streaming/stream",
        "query_string": b"",
        "root_path": "",
        "headers": [],
        "client": ("127.0.0.1", 12345),
        "server": ("test", 80),
        "http_version": "1.1",
    }
    task = asyncio.create_task(app(scope, receive, send))
    try:
        await asyncio.wait_for(first_sent.wait(), timeout=2)
        assert not task.done()
        release.set()
        await asyncio.wait_for(task, timeout=2)
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    assert messages[0]["status"] == 200
    assert b"".join(m.get("body", b"") for m in messages) == b"first\x00second\xff"


@pytest.mark.anyio
async def test_prepare_app_resets_all_run_state(app_service, owner):
    events = []

    @asynccontextmanager
    async def lifespan(app):
        events.append("enter")
        yield
        events.append("exit")

    old_app = app_service.get_app()
    app_service.include_router(
        router=make_router(), extension_label=owner.label, prefix="/old"
    )
    app_service.mount(
        path="/child",
        app=FastAPI(),
        extension_label=owner.label,
        auth="public",
        lifespan=lifespan,
    )

    @old_app.middleware("http")
    async def old_middleware(request, call_next):
        return JSONResponse({"old": True})

    app_service.freeze()
    async with old_app.router.lifespan_context(old_app):
        pass
    app_service.request_shutdown()
    new_app = Server(
        services=old_app.state.services,
        in_memory_admin_username="admin",
        in_memory_admin_password=SecretStr("admin"),
    )._prepare_app()
    assert new_app is not old_app
    assert not app_service.is_shutting_down
    assert new_app.state.services is old_app.state.services
    assert not app_service.has_registrations(extension_label=owner.label)
    assert app_service.get_registration_for_path(path="/child/hello") is None
    assert "/old/hello" not in new_app.openapi()["paths"]
    app_service.include_router(
        router=make_router(), extension_label=owner.label, prefix="/new"
    )
    app_service.freeze()
    async with new_app.router.lifespan_context(new_app):
        async with make_client(app=new_app) as client:
            assert (await client.get("/new/hello", headers=auth_headers())).json() == {
                "hello": "plugin"
            }
    assert events == ["enter", "exit"]


def make_plugins_service(app_service, tmp_path):
    wired = build_plugins_service(
        app_service=app_service,
        release_service=MagicMock(),
        paths_service=make_mock_paths_service(extensions_directory=tmp_path),
        extension_services=MagicMock(),
    )
    return wired


def _long_running_plugin():
    plugin = Plugin()

    async def on_running():
        await plugin.stop_event.wait()

    plugin.on_running = on_running
    return plugin


# A plugin that has registered HTTP routes or mounts can only leave with a server
# restart: unload and reload are refused, forced or not and whatever its state, before
# anything is stopped.
@pytest.mark.anyio
@pytest.mark.parametrize(
    "method,kwargs",
    [
        ("unload_extension", {}),
        ("unload_extension", {"force": True, "timeout": 0}),
        ("reload_extension", {}),
        ("reload_extension", {"force": True}),
    ],
)
@pytest.mark.parametrize("running", [True, False], ids=["running", "initialized"])
async def test_http_owner_cannot_be_unloaded_or_reloaded(
    app_service, tmp_path, method, kwargs, running
):
    wired = make_plugins_service(app_service=app_service, tmp_path=tmp_path)
    service = wired.service
    plugin = _long_running_plugin()
    await wired.extensions.load_extension(loaded=plugin, kind=wired.kind)
    app_service.include_router(
        router=make_router(), extension_label=plugin.label, prefix="/http"
    )
    if running:
        await service.start_plugin_by_plugin_id(
            plugin_id=plugin.plugin_id, blocking=True
        )

    with pytest.raises(ExtensionRequiresServerRestartError, match="server restart"):
        await getattr(wired.extensions, method)(label=plugin.label, **kwargs)

    assert plugin.status.state == (State.RUNNING if running else State.INITIALIZED)
    assert service.get_plugin_by_plugin_id(plugin_id=plugin.plugin_id) is plugin
    if running:
        await plugin.cancel()


@pytest.mark.anyio
async def test_http_owner_can_be_started_stopped_restarted_and_cancelled(
    app_service, tmp_path
):
    wired = make_plugins_service(app_service=app_service, tmp_path=tmp_path)
    service = wired.service
    plugin = _long_running_plugin()
    await wired.extensions.load_extension(loaded=plugin, kind=wired.kind)
    app_service.include_router(
        router=make_router(), extension_label=plugin.label, prefix="/http"
    )
    plugin_id = plugin.plugin_id

    for action, state in [
        (service.start_plugin_by_plugin_id, State.RUNNING),
        (service.restart_plugin_by_plugin_id, State.RUNNING),
        (service.stop_plugin_by_plugin_id, State.STOPPED),
        (service.start_plugin_by_plugin_id, State.RUNNING),
        (service.cancel_plugin_by_plugin_id, State.CANCELLED),
    ]:
        await action(plugin_id=plugin_id, blocking=True)
        assert plugin.status.state == state


@pytest.mark.anyio
async def test_plugin_gate_middleware_tracks_plugin_state(app_service, tmp_path):
    wired = make_plugins_service(app_service=app_service, tmp_path=tmp_path)
    app_service.get_app().state.services.extensions_service = wired.extensions
    plugin = _long_running_plugin()
    await wired.extensions.load_extension(loaded=plugin, kind=wired.kind)
    child = FastAPI()

    @child.get("/ping")
    async def ping():
        return {"ok": True}

    app_service.include_router(
        router=make_router(), extension_label=plugin.label, prefix="/plugin"
    )
    app_service.mount(
        path="/public", app=child, extension_label=plugin.label, auth="public"
    )
    app_service.freeze()
    app = app_service.get_app()

    async with make_client(app=app) as client:
        # INITIALIZED: unauthenticated protected route still gets 401 before gating.
        assert (await client.get("/plugin/hello")).status_code == 401
        assert (
            await client.get("/plugin/hello", headers=auth_headers())
        ).status_code == 503
        assert (await client.get("/public/ping")).status_code == 503

        # RUNNING: both router and mount serve normally.
        await plugin.start()
        await plugin.wait_until_started()
        assert (
            await client.get("/plugin/hello", headers=auth_headers())
        ).status_code == 200
        assert (await client.get("/public/ping")).status_code == 200

        # STOPPED: gated immediately with 503.
        await plugin.stop()
        await plugin.wait_until_stopped()
        assert (
            await client.get("/plugin/hello", headers=auth_headers())
        ).status_code == 503
        assert (await client.get("/public/ping")).status_code == 503

        # Restarted (RUNNING again): open again without re-registering routes.
        await plugin.start()
        await plugin.wait_until_started()
        assert (
            await client.get("/plugin/hello", headers=auth_headers())
        ).status_code == 200
        assert (await client.get("/public/ping")).status_code == 200

        # CANCELLED: gated with 503.
        await plugin.cancel()
        assert (
            await client.get("/plugin/hello", headers=auth_headers())
        ).status_code == 503
        assert (await client.get("/public/ping")).status_code == 503


# Routes an extension registered before it failed to load are never served.
@pytest.mark.anyio
async def test_routes_of_an_extension_that_is_not_loaded_are_unavailable(
    app_service, tmp_path
):
    wired = make_plugins_service(app_service=app_service, tmp_path=tmp_path)
    app_service.get_app().state.services.extensions_service = wired.extensions
    app_service.mount(
        path="/orphan", app=FastAPI(), extension_label="tests.never_loaded"
    )
    app_service.freeze()
    with pytest.raises(ExtensionLabelNotFoundError):
        wired.extensions.get_extension_by_label(label="tests.never_loaded")

    async with make_client(app=app_service.get_app()) as client:
        response = await client.get("/orphan/docs", headers=auth_headers())

    assert response.status_code == 503


@pytest.mark.anyio
async def test_serve_configuration_and_shutdown_request(
    server_config, monkeypatch, tmp_path
):
    import consortium.server.services.app_service as app_module

    ssl_key = tmp_path / "test.key"
    ssl_cert = tmp_path / "test.crt"
    ssl_key.write_text("key")
    ssl_cert.write_text("cert")

    app_service = prepared_app_service(
        server_config=server_config.model_copy(
            update={
                "server_header": "custom",
                "ssl_keyfile": ssl_key,
                "ssl_certfile": ssl_cert,
            }
        )
    )
    app = app_service.get_app()
    with pytest.raises(AppLifecycleError, match="Freeze"):
        await app_service.serve()
    app_service.freeze()
    uvicorn_server = MagicMock(started=True)

    async def serve():
        app_service.request_shutdown()
        assert uvicorn_server.should_exit is True
        assert app_service.is_shutting_down

    uvicorn_server.serve = serve
    factory = MagicMock(return_value=uvicorn_server)
    monkeypatch.setattr(app_module.uvicorn, "Server", factory)
    await app_service.serve()
    passed_config = factory.call_args.args[0]
    assert passed_config.app is app
    assert passed_config.lifespan == "on"
    assert passed_config.headers == [("Server", "custom")]
    assert passed_config.ssl_keyfile == ssl_key
    assert passed_config.ssl_certfile == ssl_cert
    app_service.request_shutdown()


@pytest.mark.anyio
@pytest.mark.parametrize("error", [OSError("in use"), SystemExit(1)])
async def test_serve_reports_bind_failure(app_service, monkeypatch, error):
    import consortium.server.services.app_service as app_module

    app_service.freeze()
    uvicorn_server = SimpleNamespace(
        started=False,
        should_exit=False,
        serve=AsyncMock(side_effect=error),
    )
    monkeypatch.setattr(app_module.uvicorn, "Server", lambda config: uvicorn_server)
    with pytest.raises(AppLifecycleError, match="HTTP server failed to start"):
        await app_service.serve()


@pytest.mark.anyio
async def test_serve_cancellation_drains_mounted_lifespans_before_returning(
    app_service, owner, monkeypatch
):
    import consortium.server.services.app_service as app_module

    events = []
    ready = asyncio.Event()

    @asynccontextmanager
    async def lifespan(app):
        events.append("enter")
        try:
            yield
        finally:
            events.append("exit")

    app_service.mount(
        path="/child", app=FastAPI(), extension_label=owner.label, lifespan=lifespan
    )
    app_service.freeze()
    app = app_service.get_app()
    uvicorn_server = SimpleNamespace(started=True, should_exit=False)

    async def serve():
        async with app.router.lifespan_context(app):
            ready.set()
            while not uvicorn_server.should_exit:
                await asyncio.sleep(0)
            events.append("drain")

    uvicorn_server.serve = serve
    monkeypatch.setattr(app_module.uvicorn, "Server", lambda config: uvicorn_server)
    task = asyncio.create_task(app_service.serve())
    await asyncio.wait_for(ready.wait(), timeout=2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, timeout=2)
    assert events == ["enter", "drain", "exit"]
    assert app_service.is_shutting_down


def test_freeze_detects_routes_added_to_included_router_later(app_service, owner):
    router = make_router()
    app_service.include_router(router=router, extension_label=owner.label, prefix="/ui")
    router.add_api_route("/hello", lambda: None, name="late_duplicate")
    with pytest.raises(
        AppRegistrationConflictError, match="Duplicate route GET /ui/hello"
    ):
        app_service.freeze()


def test_server_config_view_is_read_only_and_cached(server_config):
    whitelist = ["192.0.2.1"]
    blacklist = ["192.0.2.2"]
    copied = server_config.model_copy(
        update={
            "remote_host_whitelist": whitelist,
            "remote_host_blacklist": blacklist,
        }
    )
    service = ServerConfigService(server_config=copied)
    whitelist.append("192.0.2.3")
    blacklist.clear()
    view = service.server_config
    assert service.server_config is view
    assert view.remote_host_whitelist == ("192.0.2.1",)
    assert view.remote_host_blacklist == ("192.0.2.2",)
    assert view.local_port == 0
    with pytest.raises(ValidationError):
        view.local_port = 4321
    with pytest.raises(AttributeError):
        view.remote_host_whitelist.append("192.0.2.4")
    with pytest.raises(AttributeError):
        view.remote_host_blacklist.clear()
    with pytest.raises(AttributeError):
        service.server_config = server_config


def test_plugin_facade_exposes_shutdown_state_only(app_service, owner):
    bind_app_service(plugin=owner, app_service=app_service)
    facade = owner.services.extension_app_service
    assert not facade.is_shutting_down
    app_service.mark_shutting_down()
    assert facade.is_shutting_down
    app_service.attach_app(app=FastAPI())
    assert not facade.is_shutting_down
    app_service.request_shutdown()
    assert facade.is_shutting_down
    with pytest.raises(AttributeError):
        facade.is_shutting_down = False
    for method in (
        "request_shutdown",
        "mark_shutting_down",
        "serve",
        "attach_app",
        "freeze",
    ):
        assert not hasattr(facade, method)


@pytest.fixture
def server_services(server_config, tmp_path):
    return build_server_services(
        server_config=server_config,
        logging_config=LoggingConfigModel(),
        server_data_directory=tmp_path,
    )


def test_services_and_app_expose_config_without_server_control(server_services):
    extension_services = server_services.to_extension_services(
        extension_label=Plugin.label
    )
    # An extension gets its own facade, never the server's HTTP lifecycle.
    assert isinstance(extension_services.extension_app_service, ExtensionAppService)
    for lifecycle_method in ("attach_app", "freeze", "serve", "mark_shutting_down"):
        assert not hasattr(extension_services.extension_app_service, lifecycle_method)
    assert (
        extension_services.server_config_service
        is server_services.server_config_service
    )
    server = Server(
        services=server_services,
        in_memory_admin_username="admin",
        in_memory_admin_password=SecretStr("admin"),
    )
    app = server._prepare_app()
    assert app.state.services is server_services
    assert app is server_services.app_service.get_app()
    config = server_services.server_config_service.server_config
    assert server_services.server_config_service.server_config is config
    with pytest.raises(AttributeError):
        config.remote_host_whitelist.append("192.0.2.1")
    assert (
        server_services.server_config_service.server_config.remote_host_whitelist == ()
    )


@pytest.mark.anyio
@pytest.mark.parametrize("binding", ["loader", "registration"])
async def test_extension_app_service_is_bound_automatically(
    server_services, owner, binding
):
    app = Server(
        services=server_services,
        in_memory_admin_username="admin",
        in_memory_admin_password=SecretStr("admin"),
    )._prepare_app()
    if binding == "loader":
        plugin = await server_services.extensions_service.load_extension_from_directory(
            directory=owner.root_directory
        )
    else:
        plugin = owner
        await server_services.extensions_service.load_extension(
            loaded=plugin, kind=server_services.plugin_kind
        )
    facade = plugin.services.extension_app_service
    assert isinstance(facade, ExtensionAppService)
    assert facade.get_app() is app
    server_services.app_service.mark_shutting_down()
    assert facade.is_shutting_down


class _HttpEventHook(BaseEventHook):
    label = "tests.http_event_hook"
    name = "HTTP event hook"
    description = "Serves a mount from an event hook."
    version = "0.1.0"
    compatible_framework_version = ">=0.1.0a1"
    authors = {"tests"}
    event_types = set()

    async def on_setup(self):
        child = FastAPI()
        child.add_api_route("/ping", lambda: {"ok": True})
        self.services.extension_app_service.mount(
            path="/hook", app=child, auth="public"
        )

    async def on_triggered(self, event):
        pass


# An extension that is not a runnable has no running state: it serves once loaded.
@pytest.mark.anyio
async def test_an_event_hook_serves_http_while_it_is_loaded(server_services):
    app = Server(
        services=server_services,
        in_memory_admin_username="admin",
        in_memory_admin_password=SecretStr("admin"),
    )._prepare_app()
    await server_services.extensions_service.load_extension(
        loaded=_HttpEventHook(), kind=server_services.event_hook_kind
    )
    server_services.app_service.freeze()

    async with make_client(app=app) as client:
        response = await client.get("/hook/ping")

    assert response.status_code == 200
    assert response.json() == {"ok": True}


class _HttpListenerTemplate(MockListenerTemplate):
    options = set()

    def __init__(self):
        super().__init__()
        child = FastAPI()
        child.add_api_route("/ping", lambda: {"ok": True})
        self.services.extension_app_service.mount(
            path="/listener", app=child, auth="public"
        )


@pytest.mark.anyio
async def test_a_listener_template_serves_http_registered_in_its_init(server_services):
    app = Server(
        services=server_services,
        in_memory_admin_username="admin",
        in_memory_admin_password=SecretStr("admin"),
    )._prepare_app()
    server_services.extensions_service.discover_extensions = MagicMock(
        return_value=DiscoveryResult(
            found=[
                DiscoveredExtension(
                    kind=server_services.listener_profile_kind,
                    extension_class=_HttpListenerTemplate,
                    directory=_HttpListenerTemplate.root_directory,
                )
            ]
        )
    )
    await server_services.extensions_service.load_framework_extensions()
    server_services.app_service.freeze()

    async with make_client(app=app) as client:
        response = await client.get("/listener/ping")

    assert response.status_code == 200
    assert response.json() == {"ok": True}


@pytest.mark.anyio
async def test_a_plugin_sees_its_app_service_errors_before_its_base_constructor_runs(
    server_services,
):
    # The server has not prepared its app, so the call fails, and the plugin sees that
    # failure rather than one from the service reading a `plugin_id` not yet created.
    plugin = await server_services.extensions_service.load_extension_from_directory(
        directory=Plugin.root_directory.parent / "mock_plugin_early_app_service",
    )

    assert plugin.app_not_prepared_seen_in_init


@pytest.mark.anyio
async def test_a_plugin_can_override_its_auth_dependency(app_service, owner):
    bind_app_service(plugin=owner, app_service=app_service)
    sub_app = FastAPI()

    @sub_app.get("/whoami")
    async def whoami(
        user: Annotated[
            object, Depends(owner.services.extension_app_service.auth.get_current_user)
        ],
    ):
        return {"username": user.username}

    owner.services.extension_app_service.mount(
        path="/override", app=sub_app, auth="application"
    )
    app_service.freeze()
    sub_app.dependency_overrides[
        owner.services.extension_app_service.auth.get_current_user
    ] = lambda: SimpleNamespace(username="stub")

    async with make_client(app=app_service.get_app()) as client:
        response = await client.get("/override/whoami")

    assert response.status_code == 200, response.text
    assert response.json() == {"username": "stub"}


@pytest.mark.anyio
async def test_extension_app_service_auth_helpers_on_mounted_app_and_router(
    app_service, owner
):
    services = app_service.get_app().state.services
    role_id = uuid.uuid4()
    fake_user = SimpleNamespace(
        username="operator",
        role=SimpleNamespace(role_id=role_id, name="OPERATOR"),
    )
    allowed_permissions = {UserPermissions.READ_ALL_ASSETS}

    def lookup_user(access_token: str):
        if access_token == "test-access-token":
            return fake_user
        raise UserAccessTokenNotFoundError(access_token=access_token)

    services.users_service.get_user_by_access_token.side_effect = lookup_user
    services.authorization_service.has_permission.side_effect = (
        lambda *, role_id, permission: permission in allowed_permissions
    )

    bind_app_service(plugin=owner, app_service=app_service)
    auth = owner.services.extension_app_service.auth
    assert isinstance(auth, ExtensionHttpAuth)

    # Mounted FastAPI sub-app (auth="application" lets us verify 401 handling inside
    # the helper directly, alongside RBAC checks).
    sub_app = FastAPI()

    @sub_app.get("/me")
    async def sub_me(user: Annotated[object, Depends(auth.get_current_user)]):
        return {
            "username": user.username,
            "can_read": auth.has_permission(user, UserPermissions.READ_ALL_ASSETS),
            "can_upload": auth.has_permission(user, UserPermissions.UPLOAD_ASSETS),
        }

    @sub_app.get(
        "/assets",
        dependencies=[auth.requires(UserPermissions.READ_ALL_ASSETS)],
    )
    async def sub_assets():
        return {"ok": True}

    @sub_app.post(
        "/upload",
        dependencies=[auth.requires(UserPermissions.UPLOAD_ASSETS)],
    )
    async def sub_upload():
        return {"uploaded": True}

    owner.services.extension_app_service.mount(
        path="/sub", app=sub_app, auth="application"
    )

    # Router included directly on the parent app.
    router = APIRouter()

    @router.get(
        "/secret",
        dependencies=[auth.requires(UserPermissions.UPLOAD_ASSETS)],
    )
    async def router_secret():
        return {"secret": True}

    owner.services.extension_app_service.include_router(
        router=router, prefix="/plugin-auth"
    )
    app_service.freeze()

    bad_token = jwt.encode(
        {"sub": "revoked-token"},
        JSON_WEB_TOKEN_SECRET_KEY,
        algorithm=JSON_WEB_TOKEN_ALGORITHMS[0],
    )

    async with make_client(app=app_service.get_app()) as client:
        # Missing, malformed, or revoked Bearer tokens return 401.
        assert (await client.get("/sub/me")).status_code == 401
        assert (
            await client.get("/sub/me", headers={"Authorization": "Bearer not-a-jwt"})
        ).status_code == 401
        assert (
            await client.get(
                "/sub/me", headers={"Authorization": f"Bearer {bad_token}"}
            )
        ).status_code == 401

        # Valid token resolves user and reflects role permissions.
        me_resp = await client.get("/sub/me", headers=auth_headers())
        assert me_resp.status_code == 200
        assert me_resp.json() == {
            "username": "operator",
            "can_read": True,
            "can_upload": False,
        }

        # Granted permission succeeds; missing permission returns 403.
        assert (
            await client.get("/sub/assets", headers=auth_headers())
        ).status_code == 200
        assert (
            await client.post("/sub/upload", headers=auth_headers())
        ).status_code == 403

        # On include_router(), the parent exception handler formats 403 as FORBIDDEN_ERROR.
        router_resp = await client.get("/plugin-auth/secret", headers=auth_headers())
        assert router_resp.status_code == 403
        assert router_resp.json()["error"]["code"] == "FORBIDDEN_ERROR"
