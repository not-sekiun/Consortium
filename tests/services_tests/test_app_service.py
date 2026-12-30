import asyncio
import uuid
from contextlib import asynccontextmanager, contextmanager
from types import SimpleNamespace
from typing import Annotated
from unittest.mock import MagicMock

import anyio
import httpx2
import jwt
import pytest
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request, WebSocket
from fastapi.responses import JSONResponse, Response, StreamingResponse
from loguru import logger
from pydantic import ValidationError
from starlette.staticfiles import StaticFiles
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from consortium.api.models.enums import State, UserPermissions
from consortium.framework.event_hooks import BaseEventHook
from consortium.framework.service_exceptions.app_service_exceptions import (
    AppConfigurationFrozenError,
    AppInvalidPathError,
    AppNotPreparedError,
    AppRegistrationConflictError,
)
from consortium.framework.service_exceptions.extensions_service_exceptions import (
    ExtensionLabelNotFoundError,
    ExtensionRequiresServerRestartError,
)
from consortium.framework.service_exceptions.users_service_exceptions import (
    UserAccessTokenNotFoundError,
    UserIDNotFoundError,
)
from consortium.server.models.logging_models import LoggingConfigModel
from consortium.server.models.server_models import ServerConfigModel
from consortium.server.server import Server
from consortium.server.server_jwt_config import (
    JSON_WEB_TOKEN_ALGORITHMS,
    JSON_WEB_TOKEN_SECRET_KEY,
)
from consortium.server.server_services import build_server_services
from consortium.server.services import app_service as app_service_module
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
    service = AppService()
    services = SimpleNamespace(
        app=service,
        server_config=config_service,
        websocket_tickets=WebsocketTicketsService(),
        users=MagicMock(),
        authorization=MagicMock(),
        # Every extension is loaded and running. The tests of the 503 gate swap in a
        # real extensions service.
        extensions=SimpleNamespace(get_by_label=lambda label: _running_plugin()),
    )
    Server(services=services)._prepare_app()
    return service


@pytest.fixture
def app_service(server_config):
    return prepared_app_service(server_config=server_config)


# Binds a plugin's services around `app_service`, as the server does at load.
def bind_app_service(plugin, app_service):
    services = app_service.get().state.services
    plugin._services = make_extension_services(
        extension_app=ExtensionAppService(
            extension_label=plugin.label,
            app_service=app_service,
            users_service=services.users,
            authorization_service=services.authorization,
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
    facade = owner.services.extension_app
    assert "Extension App Service" in str(facade)
    assert "ExtensionAppService" in repr(facade)
    facade.include_router(router=make_router(), prefix="/plugin/")
    app_service.include_router(
        router=make_router(name="second_hello"),
        extension_label=owner.label,
        prefix="/plugin/admin",
    )
    app_service.freeze()
    async with make_client(app=app_service.get()) as client:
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
    owner.services.extension_app.mount(
        path="/ui/", app=StaticFiles(directory=tmp_path, html=True), auth="public"
    )
    app_service.freeze()
    async with make_client(app=app_service.get()) as client:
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

    async with make_client(app=app_service.get()) as client:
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
        with TestClient(app_service.get()).websocket_connect(url) as websocket:
            return websocket.receive_text() == "hello"
    except WebSocketDisconnect:
        return False


@pytest.mark.parametrize("kind", ["router", "mount"])
def test_required_auth_needs_a_ticket_for_a_websocket(app_service, owner, kind):
    services = app_service.get().state.services
    live_user_id, ended_user_id = str(uuid.uuid4()), str(uuid.uuid4())

    def get_user(user_id):
        if user_id != live_user_id:
            raise UserIDNotFoundError(user_id=user_id)
        return SimpleNamespace(user_id=user_id)

    services.users.get.side_effect = get_user
    issue_ticket = services.websocket_tickets.issue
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
    app_service.get().state.services.extensions = SimpleNamespace(
        get_by_label=lambda label: plugin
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

    async with make_client(app=app_service.get()) as client:
        response = await client.get("/plugin/crash", headers=auth_headers())

    assert response.status_code == 500
    assert response.json()["error"]["code"] == "INTERNAL_SERVER_ERROR"
    assert "internal secret detail" not in response.text


# Collects what the request log writes while it is entered.
@contextmanager
def _request_log():
    lines = []
    sink_id = logger.add(
        lambda message: lines.append(message.record),
        filter=lambda record: record["extra"].get("logger_name") == "REST API",
        format="{message}",
    )
    try:
        yield lines
    finally:
        logger.remove(sink_id)


# Ended normally, the client would take what it got for the whole response.
@pytest.mark.anyio
async def test_a_stream_that_fails_half_way_is_logged_and_not_completed(
    app_service, owner
):
    child = FastAPI()

    @child.get("/export")
    async def export():
        async def chunks():
            yield b"first half,"
            raise RuntimeError("source failed")

        return StreamingResponse(chunks())

    app_service.mount(
        path="/plugin", app=child, extension_label=owner.label, auth="public"
    )
    app_service.freeze()
    app = app_service.get()
    messages = []

    async def recording_app(scope, receive, send):
        async def record(message):
            messages.append(message)
            await send(message)

        await app(scope, receive, record)

    with _request_log() as log:
        async with make_client(app=recording_app) as client:
            with pytest.raises(RuntimeError, match="source failed"):
                await client.get("/plugin/export")

    assert [message["type"] for message in messages] == [
        "http.response.start",
        "http.response.body",
    ]
    assert messages[-1]["more_body"] is True
    assert "/plugin/export - 200 OK" in log[0]["message"]
    assert log[-1]["level"].name == "ERROR"
    assert str(log[-1]["exception"].value) == "source failed"


# Codes that Python's list of status codes does not have, as proxies use.
@pytest.mark.anyio
@pytest.mark.parametrize("status_code", [299, 499, 520, 600])
async def test_a_response_with_an_unlisted_status_code_is_passed_on(
    app_service, owner, status_code
):
    child = FastAPI()

    @child.get("/")
    async def respond():
        return Response(content="from upstream", status_code=status_code)

    app_service.mount(
        path="/plugin", app=child, extension_label=owner.label, auth="public"
    )
    app_service.freeze()

    with _request_log() as log:
        async with make_client(app=app_service.get()) as client:
            response = await client.get("/plugin/")

    assert (response.status_code, response.text) == (status_code, "from upstream")
    assert [f"/plugin/ - {status_code}" in line["message"] for line in log] == [True]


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
    async with make_client(app=app_service.get()) as client:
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
    async with make_client(app=app_service.get()) as client:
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
    async with make_client(app=app_service.get()) as client:
        response = await client.get("/ui/hello")
        assert response.status_code == (503 if restriction == "shutdown" else 403)


@pytest.mark.parametrize(
    ("restriction", "allowed_host", "refused_host"),
    [
        ({"remote_host_whitelist": ("192.0.2.1",)}, "192.0.2.1", "192.0.2.2"),
        ({"remote_host_blacklist": ("192.0.2.1",)}, "192.0.2.2", "192.0.2.1"),
        ({"remote_host_whitelist": ("10.0.0.0/8",)}, "10.1.2.3", "11.0.0.1"),
        (
            {"remote_host_blacklist": ("10.0.0.0/8", "2001:DB8::1")},
            "2001:db8::2",
            "2001:db8::1",
        ),
    ],
    ids=["whitelist", "blacklist", "subnet", "other spelling"],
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
    app = app_service.get()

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
    app = app_service.get()
    async with app.router.lifespan_context(app):
        assert events == ["enter 0", "enter 1"]
    assert events == ["enter 0", "enter 1", "exit 1", "exit 0"]


# As Starlette does for the lifespan of the app that it runs.
def test_requests_and_websockets_get_the_state_of_their_mounts_lifespan(
    app_service, owner
):
    def make_child(name):
        child = FastAPI()

        @child.get("/")
        async def read(request: Request):
            request.state.seen = True
            return getattr(request.state, "pool", None)

        @child.websocket("/ws")
        async def read_from_websocket(websocket: WebSocket):
            await websocket.accept()
            await websocket.send_json(websocket.state.pool)
            await websocket.close()

        @asynccontextmanager
        async def lifespan(app):
            yield {"pool": name}

        return child, lifespan

    for name in ("one", "two"):
        child, lifespan = make_child(name)
        app_service.mount(
            path=f"/{name}",
            app=child,
            extension_label=owner.label,
            auth="public",
            lifespan=lifespan,
        )
    app_service.mount(
        path="/without",
        app=make_child("unused")[0],
        extension_label=owner.label,
        auth="public",
    )
    app_service.freeze()

    with TestClient(app_service.get(), client=("127.0.0.1", 50000)) as client:
        assert client.get("/one/").json() == "one"
        assert client.get("/two/").json() == "two"
        assert client.get("/without/").json() is None
        with client.websocket_connect("/one/ws") as websocket:
            assert websocket.receive_json() == "one"


# Mounts, in order: one lifespan that works, one that fails at `point`, and one that works.
@pytest.mark.anyio
@pytest.mark.parametrize(
    "point", ["entering", "serving", "exiting", "stuck entering", "stuck exiting"]
)
async def test_a_failing_lifespan_affects_only_its_own_mount(
    app_service, owner, point, monkeypatch
):
    # The limits have no public setting; shortened so the test does not take a minute.
    monkeypatch.setattr(app_service_module, "_LIFESPAN_STARTUP_TIMEOUT_SECONDS", 0.2)
    monkeypatch.setattr(app_service_module, "_LIFESPAN_SHUTDOWN_TIMEOUT_SECONDS", 0.2)
    events = []
    fail = asyncio.Event()

    def working(name):
        @asynccontextmanager
        async def lifespan(app):
            events.append(f"enter {name}")
            yield
            events.append(f"exit {name}")

        return lifespan

    async def crash():
        await fail.wait()
        raise RuntimeError("lifespan boom")

    @asynccontextmanager
    async def failing(app):
        if point == "entering":
            raise RuntimeError("lifespan boom")
        if point == "stuck entering":
            await asyncio.Event().wait()
        # A task group cancels the task that entered it when one of its tasks fails, as
        # the session managers of some ASGI apps do.
        async with anyio.create_task_group() as task_group:
            if point == "serving":
                task_group.start_soon(crash)
            yield
            if point == "stuck exiting":
                try:
                    await asyncio.Event().wait()
                finally:
                    # Cancelling it is waited for as well.
                    await asyncio.sleep(0.01)
                    events.append("cancelled failing")
        raise RuntimeError("lifespan boom")

    for name, lifespan in (
        ("first", working("first")),
        ("failing", failing),
        ("last", working("last")),
    ):
        child = FastAPI()
        child.include_router(router=make_router())
        app_service.mount(
            path=f"/{name}",
            app=child,
            extension_label=owner.label,
            auth="public",
            lifespan=lifespan,
        )
    app_service.freeze()
    app = app_service.get()

    async def statuses(client):
        return [
            (await client.get(f"/{name}/hello")).status_code
            for name in ("first", "failing", "last")
        ]

    async with app.router.lifespan_context(app), make_client(app=app) as client:
        if point not in ("entering", "stuck entering"):
            assert await statuses(client) == [200, 200, 200]
        if point == "serving":
            fail.set()
            async with asyncio.timeout(2):
                while (await client.get("/failing/hello")).status_code != 503:
                    await asyncio.sleep(0)
        if point not in ("exiting", "stuck exiting"):
            assert await statuses(client) == [200, 503, 200]

    cancelled = ["cancelled failing"] if point == "stuck exiting" else []
    assert events == [
        "enter first",
        "enter last",
        "exit last",
        *cancelled,
        "exit first",
    ]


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
    app = app_service.get()
    with pytest.raises(ValueError, match="caller boom"):
        async with app.router.lifespan_context(app):
            raise ValueError("caller boom")
    assert events == ["enter", "exit"]


@pytest.mark.anyio
async def test_native_middleware_before_freeze(app_service, owner):
    app = app_service.get()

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
def test_registration_requires_prepared_and_unfrozen_app(app_service, owner, method):
    def register(service):
        if method == "include_router":
            service.include_router(
                router=make_router(), extension_label=owner.label, prefix="/plugin"
            )
        else:
            service.mount(path="/plugin", app=FastAPI(), extension_label=owner.label)

    with pytest.raises(AppNotPreparedError):
        register(service=AppService())
    with pytest.raises(AppNotPreparedError):
        AppService().get()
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
    app = app_service.get()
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
    assert app_service.find_registration_for_path(path=path) is None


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
    registered = app_service.find_registration_for_path(path="/ui")
    with pytest.raises(AppRegistrationConflictError):
        register(kind=second_kind, path="/ui/", name="second")
    assert app_service.find_registration_for_path(path="/ui") is registered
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
    routes = list(app_service.get().routes)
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
    assert app_service.get().routes == routes
    if not same_owner:
        assert not app_service.has_registrations(extension_label=other_owner.label)


# A router can gain routes after it was registered. A conflict that causes is found when
# HTTP configuration is frozen, and only the router at fault stops being served.
@pytest.mark.anyio
@pytest.mark.parametrize("late_first", [True, False])
@pytest.mark.parametrize("duplicate", ["route", "operation_id"])
async def test_a_late_conflicting_route_disables_only_its_own_router(
    app_service, owner, other_owner, duplicate, late_first
):
    late_router = make_router(name="late_hello")

    def register_late():
        app_service.include_router(
            router=late_router, extension_label=other_owner.label, prefix="/late"
        )

    if late_first:
        register_late()
    app_service.include_router(
        router=make_router(operation_id="plugin_operation"),
        extension_label=owner.label,
        prefix="/ui",
    )
    if not late_first:
        register_late()
    late_router.add_api_route(
        "/hello" if duplicate == "route" else "/added",
        lambda: None,
        operation_id="plugin_operation" if duplicate == "operation_id" else "added",
    )
    # An extension that registers afterwards is not refused for a conflict of others.
    app_service.mount(path="/other", app=FastAPI(), extension_label="tests.unrelated")
    app_service.freeze()

    app = app_service.get()
    async with make_client(app=app) as client:
        late = await client.get("/late/hello", headers=auth_headers())
        other = await client.get("/ui/hello", headers=auth_headers())
    assert (late.status_code, other.status_code) == (503, 200)
    paths = app.openapi()["paths"]
    assert "/ui/hello" in paths
    assert "/late/hello" not in paths


def test_openapi_regeneration_and_mounted_schema_independence(app_service, owner):
    app = app_service.get()
    initial = app.openapi()
    app_service.include_router(
        router=make_router(), extension_label=owner.label, prefix="/ui"
    )
    child = FastAPI()
    child.include_router(router=make_router(path="/independent", name="independent"))
    app_service.mount(path="/child", app=child, extension_label=owner.label)
    # A schema read while extensions still register does not hide a later route.
    assert "/ui/hello" in app.openapi()["paths"]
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
    async with make_client(app=app_service.get()) as client:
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
    async with make_client(app=app_service.get()) as client:
        assert (await client.get("/docs")).status_code == 200
        assert (await client.post("/docs")).status_code == 405


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("config", "host", "status", "status_with_token"),
    [
        ({"api_docs": "public"}, "192.0.2.1", 200, 200),
        ({"api_docs": "authorized"}, "192.0.2.1", 401, 200),
        ({"api_docs": "authorized"}, "127.0.0.1", 401, 200),
        ({"api_docs": "local"}, "127.0.0.1", 200, 200),
        ({"api_docs": "local"}, "::1", 200, 200),
        ({"api_docs": "local"}, "192.0.2.1", 401, 404),
        ({"api_docs": "none"}, "127.0.0.1", 401, 404),
        (
            {"api_docs": "public", "remote_host_blacklist": ("192.0.2.1",)},
            "192.0.2.1",
            403,
            403,
        ),
        (
            {"api_docs": "authorized", "remote_host_blacklist": ("192.0.2.1",)},
            "192.0.2.1",
            403,
            403,
        ),
        (
            {"api_docs": "local", "remote_host_whitelist": ("192.0.2.1",)},
            "127.0.0.1",
            403,
            403,
        ),
    ],
)
async def test_api_docs_are_served_only_to_those_the_setting_allows(
    server_config, config, host, status, status_with_token
):
    app = prepared_app_service(
        server_config=server_config.model_copy(update=config)
    ).get()
    transport = httpx2.ASGITransport(app=app, client=(host, 1234))
    async with httpx2.AsyncClient(
        transport=transport, base_url="http://test"
    ) as client:
        for path in ("/docs", "/redoc", "/openapi.json"):
            assert (await client.get(path)).status_code == status
            response = await client.get(path, headers=auth_headers())
            assert response.status_code == status_with_token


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
    app = app_service.get()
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

    old_app = app_service.get()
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
    app_service.mark_shutting_down()
    new_app = Server(services=old_app.state.services)._prepare_app()
    assert new_app is not old_app
    assert not app_service.is_shutting_down
    assert new_app.state.services is old_app.state.services
    assert not app_service.has_registrations(extension_label=owner.label)
    assert app_service.find_registration_for_path(path="/child/hello") is None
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
        ("unload", {}),
        ("unload", {"force": True, "timeout": 0}),
        ("reload", {}),
        ("reload", {"force": True}),
    ],
)
@pytest.mark.parametrize("running", [True, False], ids=["running", "initialized"])
async def test_http_owner_cannot_be_unloaded_or_reloaded(
    app_service, tmp_path, method, kwargs, running
):
    wired = make_plugins_service(app_service=app_service, tmp_path=tmp_path)
    service = wired.service
    plugin = _long_running_plugin()
    await wired.extensions.load(loaded=plugin, kind=wired.kind)
    app_service.include_router(
        router=make_router(), extension_label=plugin.label, prefix="/http"
    )
    if running:
        await service.start(plugin_id=plugin.plugin_id, blocking=True)

    with pytest.raises(ExtensionRequiresServerRestartError, match="server restart"):
        await getattr(wired.extensions, method)(label=plugin.label, **kwargs)

    assert plugin.status.state == (State.RUNNING if running else State.INITIALIZED)
    assert service.get(plugin_id=plugin.plugin_id) is plugin
    if running:
        await plugin.cancel()


@pytest.mark.anyio
async def test_http_owner_can_be_started_stopped_restarted_and_cancelled(
    app_service, tmp_path
):
    wired = make_plugins_service(app_service=app_service, tmp_path=tmp_path)
    service = wired.service
    plugin = _long_running_plugin()
    await wired.extensions.load(loaded=plugin, kind=wired.kind)
    app_service.include_router(
        router=make_router(), extension_label=plugin.label, prefix="/http"
    )
    plugin_id = plugin.plugin_id

    for action, state in [
        (service.start, State.RUNNING),
        (service.restart, State.RUNNING),
        (service.stop, State.STOPPED),
        (service.start, State.RUNNING),
        (service.cancel, State.CANCELLED),
    ]:
        await action(plugin_id=plugin_id, blocking=True)
        assert plugin.status.state == state


@pytest.mark.anyio
async def test_plugin_gate_middleware_tracks_plugin_state(app_service, tmp_path):
    wired = make_plugins_service(app_service=app_service, tmp_path=tmp_path)
    app_service.get().state.services.extensions = wired.extensions
    plugin = _long_running_plugin()
    await wired.extensions.load(loaded=plugin, kind=wired.kind)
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
    app = app_service.get()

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
    app_service.get().state.services.extensions = wired.extensions
    app_service.mount(
        path="/orphan", app=FastAPI(), extension_label="tests.never_loaded"
    )
    app_service.freeze()
    with pytest.raises(ExtensionLabelNotFoundError):
        wired.extensions.get_by_label(label="tests.never_loaded")

    async with make_client(app=app_service.get()) as client:
        response = await client.get("/orphan/docs", headers=auth_headers())

    assert response.status_code == 503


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
    view = service.current
    assert service.current is view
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
        service.current = server_config


@pytest.mark.anyio
async def test_an_extension_can_read_the_api_schema_and_call_the_api(
    app_service, owner, other_owner
):
    bind_app_service(plugin=owner, app_service=app_service)
    app_service.include_router(
        router=make_router(), extension_label=other_owner.label, prefix="/other"
    )
    app_service.freeze()
    facade = owner.services.extension_app

    assert facade.get_openapi_schema() == app_service.get().openapi()
    assert {"/api/login", "/other/hello"} <= facade.get_openapi_schema()["paths"].keys()
    async with make_client(app=facade.call_api) as client:
        assert (await client.get("/other/hello")).status_code == 401
        response = await client.get("/other/hello", headers=auth_headers())
        assert response.json() == {"hello": "plugin"}


@pytest.fixture
def server_services(server_config, tmp_path):
    return build_server_services(
        server_config=server_config,
        logging_config=LoggingConfigModel(),
        log_color=False,
        server_data_directory=tmp_path,
    )


def test_services_and_app_expose_config_without_server_control(server_services):
    extension_services = server_services.to_extension_services(
        extension_label=Plugin.label
    )
    # An extension gets its own facade, never the server's HTTP lifecycle.
    assert isinstance(extension_services.extension_app, ExtensionAppService)
    for lifecycle_method in ("attach", "freeze", "mark_shutting_down"):
        assert not hasattr(extension_services.extension_app, lifecycle_method)
    assert extension_services.server_config is server_services.server_config
    server = Server(services=server_services)
    app = server._prepare_app()
    assert app.state.services is server_services
    assert app is server_services.app.get()
    config = server_services.server_config.current
    assert server_services.server_config.current is config
    with pytest.raises(AttributeError):
        config.remote_host_whitelist.append("192.0.2.1")
    assert server_services.server_config.current.remote_host_whitelist == ()


@pytest.mark.anyio
@pytest.mark.parametrize("binding", ["loader", "registration"])
async def test_extension_app_service_is_bound_automatically(
    server_services, owner, binding
):
    Server(services=server_services)._prepare_app()
    if binding == "loader":
        plugin = await server_services.extensions.load_from_directory(
            directory=owner.root_directory
        )
    else:
        plugin = owner
        await server_services.extensions.load(
            loaded=plugin, kind=server_services.plugin_kind
        )
    facade = plugin.services.extension_app
    assert isinstance(facade, ExtensionAppService)
    facade.include_router(router=make_router(), prefix="/bound")
    assert server_services.app.has_registrations(extension_label=plugin.label)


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
        self.services.extension_app.mount(path="/hook", app=child, auth="public")

    async def on_triggered(self, event):
        pass


# An extension that is not a runnable has no running state: it serves once loaded.
@pytest.mark.anyio
async def test_an_event_hook_serves_http_while_it_is_loaded(server_services):
    app = Server(services=server_services)._prepare_app()
    await server_services.extensions.load(
        loaded=_HttpEventHook(), kind=server_services.event_hook_kind
    )
    server_services.app.freeze()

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
        self.services.extension_app.mount(path="/listener", app=child, auth="public")


@pytest.mark.anyio
async def test_a_listener_template_serves_http_registered_in_its_init(server_services):
    app = Server(services=server_services)._prepare_app()
    server_services.extensions.discover = MagicMock(
        return_value=DiscoveryResult(
            found=[
                DiscoveredExtension(
                    kind=server_services.listener_template_kind,
                    extension_class=_HttpListenerTemplate,
                    directory=_HttpListenerTemplate.root_directory,
                )
            ]
        )
    )
    await server_services.extensions.load_all()
    server_services.app.freeze()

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
    plugin = await server_services.extensions.load_from_directory(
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
            object, Depends(owner.services.extension_app.auth.get_current_user)
        ],
    ):
        return {"username": user.username}

    owner.services.extension_app.mount(
        path="/override", app=sub_app, auth="application"
    )
    app_service.freeze()
    sub_app.dependency_overrides[owner.services.extension_app.auth.get_current_user] = (
        lambda: SimpleNamespace(username="stub")
    )

    async with make_client(app=app_service.get()) as client:
        response = await client.get("/override/whoami")

    assert response.status_code == 200, response.text
    assert response.json() == {"username": "stub"}


@pytest.mark.anyio
async def test_extension_app_service_auth_helpers_on_mounted_app_and_router(
    app_service, owner
):
    services = app_service.get().state.services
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

    services.users.get_by_access_token.side_effect = lookup_user
    services.authorization.has_permission.side_effect = lambda *, role_id, permission: (
        permission in allowed_permissions
    )

    bind_app_service(plugin=owner, app_service=app_service)
    auth = owner.services.extension_app.auth
    assert isinstance(auth, ExtensionHttpAuth)

    # Mounted FastAPI sub-app (auth="application" lets us verify 401 handling inside
    # the helper directly, alongside RBAC checks).
    sub_app = FastAPI()

    @sub_app.get("/me")
    async def sub_me(user: Annotated[object, Depends(auth.get_current_user)]):
        return {
            "username": user.username,
            "can_read": auth.has_permission(user, UserPermissions.READ_ALL_ASSETS),
            "can_upload": auth.has_permission(user, UserPermissions.UPLOAD_ASSET),
        }

    @sub_app.get(
        "/assets",
        dependencies=[auth.requires(UserPermissions.READ_ALL_ASSETS)],
    )
    async def sub_assets():
        return {"ok": True}

    @sub_app.post(
        "/upload",
        dependencies=[auth.requires(UserPermissions.UPLOAD_ASSET)],
    )
    async def sub_upload():
        return {"uploaded": True}

    owner.services.extension_app.mount(path="/sub", app=sub_app, auth="application")

    # Router included directly on the parent app.
    router = APIRouter()

    @router.get(
        "/secret",
        dependencies=[auth.requires(UserPermissions.UPLOAD_ASSET)],
    )
    async def router_secret():
        return {"secret": True}

    owner.services.extension_app.include_router(router=router, prefix="/plugin-auth")
    app_service.freeze()

    bad_token = jwt.encode(
        {"sub": "revoked-token"},
        JSON_WEB_TOKEN_SECRET_KEY,
        algorithm=JSON_WEB_TOKEN_ALGORITHMS[0],
    )

    async with make_client(app=app_service.get()) as client:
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
