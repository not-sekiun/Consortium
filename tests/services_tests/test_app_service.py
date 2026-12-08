import asyncio
import uuid
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx2
import jwt
import pytest
from fastapi import APIRouter, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import SecretStr, ValidationError
from starlette.staticfiles import StaticFiles

from consortium.framework._core.components.component_status import State
from consortium.framework.plugins.base_plugin import BasePlugin
from consortium.server.exceptions.service_exceptions.app_service_exceptions import (
    AppConfigurationFrozenError,
    AppInvalidPathError,
    AppLifecycleError,
    AppNotPreparedError,
    AppRegistrationConflictError,
)
from consortium.server.exceptions.service_exceptions.plugins_service_exceptions import (
    PluginRequiresServerRestartError,
    PluginSetupError,
)
from consortium.server.models.logging_models import LoggingConfigModel
from consortium.server.models.server_models import ServerConfigModel
from consortium.server.objects.server_objects import ServerStatus
from consortium.server.server import Server
from consortium.server.server_services import build_server_services
from consortium.server.services.app_service import AppService
from consortium.server.services.plugin_app_service import PluginAppService
from consortium.server.services.plugins_service import PluginsService
from consortium.server.services.server_config_service import ServerConfigService
from consortium.server.utils import (
    JSON_WEB_TOKEN_ALGORITHMS,
    JSON_WEB_TOKEN_SECRET_KEY,
)
from tests.services_tests.mocks.paths_service import make_mock_paths_service
from tests.services_tests.mocks.plugins.mock_plugin_valid.plugin import Plugin


@pytest.fixture
def owner():
    plugin = Plugin()
    plugin.status._transition_to_started()
    plugin.status._transition_to_running()
    return plugin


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
        users_service=MagicMock(),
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
    with pytest.raises(RuntimeError, match="App service has not been bound"):
        _ = owner.app_service
    owner._app_service = PluginAppService(plugin=owner, app_service=app_service)
    facade = owner.app_service
    assert facade is owner.app_service
    assert facade.get_app() is app_service.get_app()
    assert "Plugin App Service" in str(facade)
    assert "PluginAppService" in repr(facade)
    facade.include_router(router=make_router(), prefix="/plugin/")
    app_service.include_router(
        router=make_router(name="second_hello"), owner=owner, prefix="/plugin/admin"
    )
    app_service.freeze()
    async with make_client(app=facade.get_app()) as client:
        assert (await client.get("/plugin/hello")).status_code == 401
        response = await client.get("/plugin/hello", headers=auth_headers())
        assert response.json() == {"hello": "plugin"}
        assert (
            await client.get("/plugin/admin/hello", headers=auth_headers())
        ).status_code == 200
    assert app_service.has_registered_owner(plugin_id=owner.plugin_id)
    assert app_service.has_registered_owner(plugin_id=str(owner.plugin_id))


@pytest.mark.anyio
async def test_public_static_files_do_not_exempt_api_or_similar_prefix(
    app_service, owner, tmp_path
):
    (tmp_path / "index.html").write_text("<h1>Plugin UI</h1>")
    owner._app_service = PluginAppService(plugin=owner, app_service=app_service)
    owner.app_service.mount(
        path="/ui/", app=StaticFiles(directory=tmp_path, html=True), auth="public"
    )
    app_service.freeze()
    async with make_client(app=app_service.get_app()) as client:
        response = await client.get("/ui/index.html")
        assert response.status_code == 200
        assert response.text == "<h1>Plugin UI</h1>"
        assert (await client.get("/api/server/release")).status_code == 401
        assert (await client.get("/uikit/index.html")).status_code == 401
    for path, policy in (
        ("/ui", "public"),
        ("/ui/index.html", "public"),
        ("/uikit", None),
    ):
        assert (
            app_service.get_mount_auth_policy(
                scope={"type": "http", "path": path, "method": "GET"}
            )
            == policy
        )


@pytest.mark.anyio
@pytest.mark.parametrize("prefix", ["/ui", "/ui/admin"])
@pytest.mark.parametrize("router_first", [True, False])
@pytest.mark.parametrize("auth", ["public", "application"])
async def test_mount_auth_respects_router_dispatch_order(
    app_service, owner, prefix, router_first, auth
):
    child = FastAPI()

    @child.api_route("/{path:path}", methods=["GET", "POST"])
    async def mounted_endpoint(path: str):
        return {"source": "mount"}

    def include_router():
        app_service.include_router(router=make_router(), owner=owner, prefix=prefix)

    if router_first:
        include_router()
    app_service.mount(path="/ui", app=child, owner=owner, auth=auth)
    if not router_first:
        include_router()
    app_service.freeze()

    path = prefix + "/hello"
    assert app_service.get_mount_auth_policy(
        scope={"type": "http", "path": path, "method": "GET"}
    ) == (None if router_first else auth)
    assert (
        app_service.get_mount_auth_policy(
            scope={"type": "http", "path": path, "method": "POST"}
        )
        == auth
    )
    async with make_client(app=app_service.get_app()) as client:
        assert (await client.get(path)).status_code == (401 if router_first else 200)
        response = await client.get(path, headers=auth_headers())
        assert response.status_code == 200
        assert response.json() == (
            {"hello": "plugin"} if router_first else {"source": "mount"}
        )
        assert (await client.post(path)).json() == {"source": "mount"}
        assert (await client.get("/ui/index.html")).json() == {"source": "mount"}


@pytest.mark.anyio
@pytest.mark.parametrize("router_first", [True, False])
async def test_public_mount_root_does_not_exempt_exact_router_route(
    app_service, owner, router_first
):
    def include_router():
        app_service.include_router(
            router=make_router(path=""), owner=owner, prefix="/ui"
        )

    if router_first:
        include_router()
    app_service.mount(path="/ui", app=FastAPI(), owner=owner, auth="public")
    if not router_first:
        include_router()
    app_service.freeze()

    async with make_client(app=app_service.get_app()) as client:
        assert (await client.get("/ui")).status_code == 401
        assert (await client.get("/ui", headers=auth_headers())).json() == {
            "hello": "plugin"
        }
        assert (await client.post("/ui")).status_code == 401
        assert (await client.post("/ui", headers=auth_headers())).status_code == 405


@pytest.mark.anyio
async def test_application_auth_preserves_mounted_challenge(app_service, owner):
    child = FastAPI()

    @child.get("/private")
    async def private(request: Request):
        if request.headers.get("x-app-token") != "secret":
            raise HTTPException(401, "App token required", {"WWW-Authenticate": "App"})
        return {"authorized": True}

    app_service.mount(path="/application", app=child, owner=owner, auth="application")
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
    app_service.mount(path="/private", app=child, owner=owner)
    app_service.freeze()
    async with make_client(app=app_service.get_app()) as client:
        assert (await client.get("/private/hello")).status_code == 401
        response = await client.get("/private/hello", headers=auth_headers())
        assert response.status_code == 200
        assert response.json() == {"hello": "plugin"}
    assert (
        app_service.get_mount_auth_policy(
            scope={"type": "http", "path": "/private", "method": "GET"}
        )
        == "required"
    )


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
    app_service.mount(path="/ui", app=child, owner=owner, auth=auth)
    app_service.freeze()
    if restriction == "shutdown":
        app_service.mark_shutting_down()
    async with make_client(app=app_service.get_app()) as client:
        response = await client.get("/ui/hello")
        assert response.status_code == (503 if restriction == "shutdown" else 403)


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
            owner=owner,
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

    app_service.mount(path="/first", app=FastAPI(), owner=owner, lifespan=first)
    app_service.mount(path="/failing", app=FastAPI(), owner=owner, lifespan=failing)
    app_service.mount(path="/never", app=FastAPI(), owner=owner, lifespan=first)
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
        path="/child", app=FastAPI(), owner=owner, lifespan=child_lifespan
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

    app_service.include_router(router=make_router(), owner=owner, prefix="/plugin")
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
            service.include_router(router=make_router(), owner=owner, prefix="/plugin")
        else:
            service.mount(path="/plugin", app=FastAPI(), owner=owner)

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
    assert not app_service.has_registered_owner(plugin_id=owner.plugin_id)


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
            app_service.include_router(router=make_router(), owner=owner, prefix=path)
        else:
            app_service.mount(path=path, app=FastAPI(), owner=owner, auth="public")
    assert app.routes == routes
    assert not app_service.has_registered_owner(plugin_id=owner.plugin_id)
    assert (
        app_service.get_mount_auth_policy(
            scope={"type": "http", "path": path, "method": "GET"}
        )
        is None
    )


@pytest.mark.parametrize("first_kind", ["router", "mount"])
@pytest.mark.parametrize("second_kind", ["router", "mount"])
def test_segment_aware_cross_owner_overlap(
    app_service, owner, other_owner, first_kind, second_kind
):
    def register(kind, path, plugin):
        if kind == "router":
            app_service.include_router(
                router=make_router(name=f"hello_{uuid.uuid4().hex}"),
                owner=plugin,
                prefix=path,
            )
        else:
            app_service.mount(path=path, app=FastAPI(), owner=plugin)

    register(kind=first_kind, path="/ui", plugin=owner)
    register(kind=second_kind, path="/uikit", plugin=other_owner)
    with pytest.raises(AppRegistrationConflictError) as raised:
        register(kind=second_kind, path="/ui/admin", plugin=other_owner)
    assert str(owner) in str(raised.value)
    assert str(other_owner) in str(raised.value)
    with pytest.raises(AppRegistrationConflictError):
        register(kind=second_kind, path="/ui", plugin=other_owner)
    app_service.freeze()


def test_same_owner_can_share_namespace_but_not_duplicate_mount(app_service, owner):
    app_service.include_router(router=make_router(), owner=owner, prefix="/ui")
    app_service.include_router(
        router=make_router(path="/second", name="second"), owner=owner, prefix="/ui"
    )
    app_service.mount(path="/ui/assets", app=FastAPI(), owner=owner)
    app_service.mount(path="/ui/assets/icons", app=FastAPI(), owner=owner)
    with pytest.raises(AppRegistrationConflictError, match="Duplicate mount"):
        app_service.mount(path="/ui/assets/", app=FastAPI(), owner=owner, auth="public")
    app_service.freeze()
    assert (
        app_service.get_mount_auth_policy(
            scope={"type": "http", "path": "/ui/assets/file", "method": "GET"}
        )
        == "required"
    )


@pytest.mark.parametrize("same_owner", [False, True])
@pytest.mark.parametrize("duplicate", ["route", "operation_id"])
def test_duplicate_routes_and_operation_ids_name_both_owners(
    app_service, owner, other_owner, duplicate, same_owner
):
    if same_owner:
        other_owner = owner
    app_service.include_router(
        router=make_router(operation_id="unique_plugin_operation"),
        owner=owner,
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
            owner=other_owner,
            prefix="/second" if duplicate == "operation_id" else "/ui",
        )
    assert str(owner) in str(raised.value)
    assert str(other_owner) in str(raised.value)
    assert app_service.get_app().routes == routes
    if not same_owner:
        assert not app_service.has_registered_owner(plugin_id=other_owner.plugin_id)


@pytest.mark.parametrize("duplicate", ["route", "operation_id"])
def test_freeze_revalidates_native_app_modifications(app_service, owner, duplicate):
    app_service.include_router(
        router=make_router(operation_id="plugin_operation"), owner=owner, prefix="/ui"
    )
    app = app_service.get_app()
    app.add_api_route(
        "/ui/hello" if duplicate == "route" else "/native",
        lambda: None,
        operation_id="plugin_operation" if duplicate == "operation_id" else "native",
    )
    with pytest.raises(AppRegistrationConflictError) as raised:
        app_service.freeze()
    assert str(owner) in str(raised.value)
    assert "framework/application" in str(raised.value)


def test_openapi_regeneration_and_mounted_schema_independence(app_service, owner):
    app = app_service.get_app()
    initial = app.openapi()
    app_service.include_router(router=make_router(), owner=owner, prefix="/ui")
    child = FastAPI()
    child.include_router(router=make_router(path="/independent", name="independent"))
    app_service.mount(path="/child", app=child, owner=owner)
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
    app_service, owner, status, expected_code, monkeypatch
):
    import consortium.server.server_exception_handlers as handlers_module

    mock_logger = MagicMock()
    monkeypatch.setattr(handlers_module, "_rest_api_logger", mock_logger)

    router = APIRouter()

    @router.get("/error")
    async def error():
        raise HTTPException(status, "internal secret detail", {"X-Error": "custom"})

    app_service.include_router(router=router, owner=owner, prefix="/plugin")
    app_service.freeze()
    async with make_client(app=app_service.get_app()) as client:
        response = await client.get("/plugin/error", headers=auth_headers())
        assert response.status_code == status
        assert response.headers["x-error"] == "custom"
        body = response.json()
        assert body["error"]["code"] == expected_code
        assert body["error"]["detail"] is None
        assert "internal secret detail" not in body["error"]["message"]
        if expected_code == "HTTP_ERROR":
            mock_logger.opt.assert_called_once()
            mock_logger.opt.return_value.error.assert_called_once()
        else:
            mock_logger.opt.assert_not_called()
        response = await client.post("/api/login", data={})
        assert response.status_code == 401
        assert response.content == b""
        # A method error on login reaches the HTTPException handler before validation.
        response = await client.get("/api/login", headers=auth_headers())
        assert response.status_code == 405


@pytest.mark.anyio
async def test_login_http_errors_remain_empty_unauthorized(app_service):
    app = app_service.get_app()
    # Localhost documentation is available without JWT auth; retain its method guard.
    async with make_client(app=app) as client:
        assert (await client.get("/docs")).status_code == 200
        assert (await client.post("/docs")).status_code == 405
    handler = app.exception_handlers[HTTPException.__mro__[1]]
    request = Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/api/login",
            "headers": [],
            "scheme": "http",
            "server": ("test", 80),
            "app": app,
        }
    )
    response = await handler(request, HTTPException(418, "hidden"))
    assert response.status_code == 401
    assert response.body == b""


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

    app_service.mount(path="/streaming", app=child, owner=owner, auth="public")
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
    app_service.include_router(router=make_router(), owner=owner, prefix="/old")
    app_service.mount(
        path="/child", app=FastAPI(), owner=owner, auth="public", lifespan=lifespan
    )

    @old_app.middleware("http")
    async def old_middleware(request, call_next):
        return JSONResponse({"old": True})

    app_service.freeze()
    async with old_app.router.lifespan_context(old_app):
        pass
    app_service.request_shutdown()
    app_service._uvicorn_server = MagicMock()
    new_app = Server(
        services=old_app.state.services,
        in_memory_admin_username="admin",
        in_memory_admin_password=SecretStr("admin"),
    )._prepare_app()
    assert new_app is not old_app
    assert not hasattr(new_app.state, "server")
    assert not app_service.is_shutting_down
    assert app_service._uvicorn_server is None
    assert new_app.state.services is old_app.state.services
    assert not app_service.has_registered_owner(plugin_id=owner.plugin_id)
    assert (
        app_service.get_mount_auth_policy(
            scope={"type": "http", "path": "/child/hello", "method": "GET"}
        )
        is None
    )
    assert "/old/hello" not in new_app.openapi()["paths"]
    assert len(new_app.user_middleware) == 5
    app_service.include_router(router=make_router(), owner=owner, prefix="/new")
    app_service.freeze()
    async with new_app.router.lifespan_context(new_app):
        async with make_client(app=new_app) as client:
            assert (await client.get("/new/hello", headers=auth_headers())).json() == {
                "hello": "plugin"
            }
    assert events == ["enter", "exit"]


def make_plugins_service(app_service, tmp_path):
    service = PluginsService(
        app_service=app_service,
        plugin_store_service=MagicMock(),
        release_service=MagicMock(),
        paths_service=make_mock_paths_service(plugins_directory=tmp_path),
        get_component_services=MagicMock(),
    )
    return service


@pytest.mark.anyio
@pytest.mark.parametrize(
    "method,kwargs",
    [
        ("unload_plugin_by_plugin_id", {}),
        ("unload_plugin_by_plugin_id", {"force_unload": True}),
        ("reload_plugin_by_plugin_id", {}),
        ("reload_plugin_by_plugin_id", {"force_unload": True}),
    ],
)
@pytest.mark.parametrize("state", [State.RUNNING, State.STOPPED, State.FATAL])
async def test_http_owner_cannot_be_unloaded_or_reloaded(
    app_service, owner, tmp_path, method, kwargs, state
):
    service = make_plugins_service(app_service=app_service, tmp_path=tmp_path)
    app_service.include_router(router=make_router(), owner=owner, prefix="/http")
    plugin = MagicMock(spec=BasePlugin)
    plugin.plugin_id = owner.plugin_id
    plugin.status = SimpleNamespace(state=state)
    plugin.stop = AsyncMock()
    plugin.cancel = AsyncMock()
    service._plugin_registry_service.get_component_by_component_id = MagicMock(
        return_value=plugin
    )
    with pytest.raises(PluginRequiresServerRestartError, match="server restart"):
        await getattr(service, method)(plugin_id=str(owner.plugin_id), **kwargs)
    plugin.stop.assert_not_awaited()
    plugin.cancel.assert_not_awaited()


@pytest.mark.anyio
async def test_http_owner_can_be_started_stopped_restarted_and_cancelled(
    app_service, owner, tmp_path
):
    service = make_plugins_service(app_service=app_service, tmp_path=tmp_path)
    app_service.include_router(router=make_router(), owner=owner, prefix="/http")
    plugin = MagicMock(spec=BasePlugin)
    plugin.plugin_id = owner.plugin_id
    plugin.start = AsyncMock()
    plugin.stop = AsyncMock()
    plugin.cancel = AsyncMock()
    plugin.wait_until_started = AsyncMock()
    plugin.wait_until_stopped = AsyncMock()
    service._plugin_registry_service.get_component_by_component_id = MagicMock(
        return_value=plugin
    )
    await service.start_plugin_by_plugin_id(plugin_id=owner.plugin_id, blocking=True)
    await service.stop_plugin_by_plugin_id(plugin_id=owner.plugin_id, blocking=True)
    await service.restart_plugin_by_plugin_id(plugin_id=owner.plugin_id, blocking=True)
    await service.cancel_plugin_by_plugin_id(plugin_id=owner.plugin_id, blocking=True)
    assert plugin.start.await_count == 2
    assert plugin.stop.await_count == 2
    assert plugin.cancel.await_count == 1


@pytest.mark.anyio
async def test_registry_guard_precedes_state_and_force_unload(app_service, tmp_path):
    service = make_plugins_service(app_service=app_service, tmp_path=tmp_path)
    registry = service._plugin_registry_service
    plugin = Plugin()
    registry._components[str(plugin.plugin_id)] = plugin
    app_service.mount(path="/http", app=FastAPI(), owner=plugin)
    assert plugin.status.state == State.INITIALIZED
    with pytest.raises(PluginRequiresServerRestartError):
        await registry.unload_component_by_component_id(
            component_id=plugin.plugin_id,
            context={
                "force_unload": True,
                "timeout": 0,
                "logger": MagicMock(),
            },
        )
    assert (
        registry.get_component_by_component_id(component_id=plugin.plugin_id) is plugin
    )


@pytest.mark.anyio
async def test_plugin_gate_middleware_tracks_plugin_state(app_service):
    plugin = Plugin()

    async def on_running():
        await plugin.stop_event.wait()

    plugin.on_running = on_running
    child = FastAPI()

    @child.get("/ping")
    async def ping():
        return {"ok": True}

    app_service.include_router(router=make_router(), owner=plugin, prefix="/plugin")
    app_service.mount(path="/public", app=child, owner=plugin, auth="public")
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


@pytest.mark.anyio
@pytest.mark.parametrize(
    "failure",
    [
        "after_registration",
        "setup_app_error",
        "app_error",
        "wrapped_app_error",
        "background",
    ],
)
async def test_framework_startup_only_propagates_http_failures(
    app_service, owner, tmp_path, failure
):
    service = make_plugins_service(app_service=app_service, tmp_path=tmp_path)
    owner.autostart = True

    async def on_setup():
        if failure == "setup_app_error":
            raise AppInvalidPathError("bad HTTP namespace")

    async def start():
        if failure == "after_registration":
            app_service.mount(path="/http", app=FastAPI(), owner=owner)
        if failure == "app_error":
            raise AppInvalidPathError("bad HTTP namespace")
        if failure == "wrapped_app_error":
            try:
                raise AppInvalidPathError("bad HTTP namespace")
            except AppInvalidPathError as exc:
                raise RuntimeError("plugin startup wrapper") from exc
        raise RuntimeError("plugin startup failure")

    owner.on_setup = on_setup
    owner.start = start
    service.get_all_plugins_from_directory = MagicMock(return_value=([owner], [], []))
    service._plugin_loader_service.resolve_component_load_order = MagicMock(
        return_value=([owner], [])
    )
    if failure == "background":
        await service.load_framework_plugins()
    else:
        with pytest.raises((AppInvalidPathError, PluginSetupError, RuntimeError)):
            await service.load_framework_plugins()


@pytest.mark.anyio
@pytest.mark.parametrize(
    "failure_at", [None, "prepare", "startup", "freeze", "serve", "cancel"]
)
async def test_server_orders_preparation_and_always_shuts_down(failure_at):
    events = []
    service = MagicMock()
    error = (
        asyncio.CancelledError() if failure_at == "cancel" else RuntimeError("failed")
    )

    def step(name):
        events.append(name)
        if failure_at == name:
            raise error

    service.freeze.side_effect = lambda: step(name="freeze")

    async def serve(**kwargs):
        step(name="serve")
        if failure_at == "cancel":
            raise error

    service.serve = serve
    server = Server(
        services=SimpleNamespace(app_service=service),
        in_memory_admin_username="admin",
        in_memory_admin_password=SecretStr("admin"),
    )
    server._prepare_app = lambda: step(name="prepare")

    async def startup():
        step(name="startup")

    async def shutdown():
        events.append("shutdown")

    server._server_startup_procedure = startup
    server._server_shutdown_procedure = shutdown
    if failure_at:
        with pytest.raises(type(error)):
            await server.start_server()
    else:
        await server.start_server()
    assert events[-1] == "shutdown"
    expected = ["prepare", "startup", "freeze", "serve"]
    if failure_at in expected:
        expected = expected[: expected.index(failure_at) + 1]
    assert events[:-1] == expected


@pytest.mark.anyio
async def test_serve_configuration_and_shutdown_request(
    app_service, monkeypatch, tmp_path
):
    import consortium.server.services.app_service as app_module

    ssl_key = tmp_path / "test.key"
    ssl_cert = tmp_path / "test.crt"
    ssl_key.write_text("key")
    ssl_cert.write_text("cert")

    app = app_service.get_app()
    config = app.state.services.server_config_service.server_config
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
    config = config.model_copy(
        update={
            "server_header": "custom",
            "ssl_keyfile": ssl_key,
            "ssl_certfile": ssl_cert,
        }
    )
    app_service._server_config_service = ServerConfigService(server_config=config)
    await app_service.serve()
    passed_config = factory.call_args.args[0]
    assert passed_config.app is app
    assert passed_config.lifespan == "on"
    assert passed_config.headers == [("Server", "custom")]
    assert passed_config.ssl_keyfile == ssl_key
    assert passed_config.ssl_certfile == ssl_cert
    assert app_service._uvicorn_server is None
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

    app_service.mount(path="/child", app=FastAPI(), owner=owner, lifespan=lifespan)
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
    assert app_service._uvicorn_server is None


@pytest.mark.anyio
async def test_stop_event_failure_does_not_prevent_component_cleanup(app_service):
    plugin = MagicMock()
    plugin.status.state = State.RUNNING
    plugin.plugin_id = uuid.uuid4()
    plugin.on_teardown = AsyncMock()
    services = SimpleNamespace(
        app_service=app_service,
        events_service=SimpleNamespace(
            trigger_event=AsyncMock(side_effect=RuntimeError("event failed"))
        ),
        listeners_service=SimpleNamespace(get_all_listeners=lambda: []),
        agent_generators_service=SimpleNamespace(get_all_agent_generators=lambda: []),
        plugins_service=SimpleNamespace(
            get_all_plugins=lambda: [plugin], stop_plugin_by_plugin_id=AsyncMock()
        ),
    )
    server = Server(
        services=services,
        in_memory_admin_username="admin",
        in_memory_admin_password=SecretStr("admin"),
    )
    server._logger = MagicMock()
    server._logger.complete = AsyncMock()
    await server._server_shutdown_procedure()
    services.plugins_service.stop_plugin_by_plugin_id.assert_awaited_once_with(
        plugin_id=plugin.plugin_id, blocking=True
    )
    plugin.on_teardown.assert_awaited_once()
    assert server._status == ServerStatus.STOPPED
    assert app_service.is_shutting_down


def test_freeze_detects_routes_added_to_included_router_later(app_service, owner):
    router = make_router()
    app_service.include_router(router=router, owner=owner, prefix="/ui")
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
    facade = PluginAppService(plugin=owner, app_service=app_service)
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
    component_services = server_services.to_component_services()
    assert not hasattr(component_services, "app_service")
    assert (
        component_services.server_config_service
        is server_services.server_config_service
    )
    server = Server(
        services=server_services,
        in_memory_admin_username="admin",
        in_memory_admin_password=SecretStr("admin"),
    )
    app = server._prepare_app()
    assert not hasattr(app.state, "server")
    assert not hasattr(server, "server_config")
    assert not hasattr(server, "_app")
    assert app.state.services is server_services
    assert app is server_services.app_service.get_app()
    config = server_services.server_config_service.server_config
    assert server_services.server_config_service.server_config is config
    with pytest.raises(AttributeError):
        config.remote_host_whitelist.append("192.0.2.1")
    assert (
        server_services.server_config_service.server_config.remote_host_whitelist == ()
    )


@pytest.mark.parametrize("binding", ["loader", "registration"])
def test_plugin_app_service_is_bound_automatically(server_services, owner, binding):
    app = Server(
        services=server_services,
        in_memory_admin_username="admin",
        in_memory_admin_password=SecretStr("admin"),
    )._prepare_app()
    if binding == "loader":
        plugin = server_services.plugins_service.get_plugin_from_directory(
            directory=owner.root_directory
        )
    else:
        plugin = owner
        server_services.plugins_service.register_plugin(plugin=plugin)
    facade = plugin.app_service
    assert isinstance(facade, PluginAppService)
    assert facade.get_app() is app
    assert plugin.app_service is facade
    server_services.app_service.mark_shutting_down()
    assert facade.is_shutting_down


def test_registration_preserves_bound_plugin_facade(server_services, owner):
    plugin = server_services.plugins_service.get_plugin_from_directory(
        directory=owner.root_directory
    )
    facade = plugin.app_service
    server_services.plugins_service.register_plugin(plugin=plugin)
    assert plugin.app_service is facade
