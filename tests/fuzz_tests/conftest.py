import contextlib
import shutil
from collections.abc import Iterator
from typing import Any

import pytest
import schemathesis
import schemathesis.python.asgi as schemathesis_asgi
from anyio.from_thread import BlockingPortal, start_blocking_portal
from pydantic import SecretStr

from consortium.server.api import login_api, websockets_api
from consortium.server.models.logging_models import LoggingConfigModel
from consortium.server.models.server_models import ServerConfigModel
from consortium.server.server import Server
from consortium.server.server_services import build_server_services
from tests.database_helpers import create_test_accounts

# This package fuzzes the REST API framework in complete isolation from tests/api_tests.
# It stands up its own Server instance and drives it entirely in-memory (no socket is ever
# bound). Because the server services are module-level singletons this suite is designed to
# be run on its own, for example with `uv run pytest tests/fuzz_tests`.
#
# Loop model (this is the crux of the setup): the Consortium server is a heavyweight
# modulith whose startup is NOT idempotent (it registers uniquely-labelled plugins and
# loads the seeded user accounts) and whose async extensions bind runtime tasks/primitives
# to the event loop that started them. It therefore behaves exactly like tests/api_tests:
# ONE event loop must run startup, every request and shutdown.
#
# Schemathesis' ASGI client starts an ASGI lifespan on its own portal on `__enter__`.
# Patching `get_client` and `_get_portal` keeps every request on `fuzz_portal` without
# triggering a duplicate server startup.


class _NoLifespanTestClient(schemathesis_asgi.ASGIClient):
    # Lifespan is driven once on `fuzz_portal` in `fuzz_server`; leave `adapter.entered`
    # False so `_ASGIAdapter.send` never starts a second lifespan.
    def __enter__(self) -> _NoLifespanTestClient:
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()


@pytest.fixture(scope="session")
def fuzz_portal() -> Iterator[BlockingPortal]:
    # A single blocking portal backs one asyncio event loop (on a dedicated thread) for the
    # whole session. Startup, every fuzz request and shutdown are all dispatched onto this
    # loop so the server's loop-bound async state is always addressed from a consistent loop.
    with start_blocking_portal(backend="asyncio") as portal:
        yield portal


@pytest.fixture(scope="session")
def patch_schemathesis_asgi_client(fuzz_portal: BlockingPortal) -> Iterator[None]:
    # Route Schemathesis' ASGI requests through `fuzz_portal` without starting a lifespan.
    original_get_client = schemathesis_asgi.get_client
    original_get_portal = schemathesis_asgi._get_portal

    def get_client(app: Any, **kwargs: Any) -> _NoLifespanTestClient:
        return _NoLifespanTestClient(app, **kwargs)

    schemathesis_asgi.get_client = get_client
    schemathesis_asgi._get_portal = lambda: fuzz_portal
    yield
    schemathesis_asgi.get_client = original_get_client
    schemathesis_asgi._get_portal = original_get_portal


@pytest.fixture(scope="session", autouse=True)
def disable_rate_limiters() -> Iterator[None]:
    # Fuzzing sends many requests to /api/login and /api/ws/ticket from the same ASGI
    # client address; disable the module-level slowapi limiters so this suite works both
    # standalone (`pytest tests/fuzz_tests`) and in an isolated xdist worker.
    rate_limited_api_modules = (login_api, websockets_api)
    for api_module in rate_limited_api_modules:
        api_module.limiter.enabled = False
    yield
    for api_module in rate_limited_api_modules:
        api_module.limiter.enabled = True


@pytest.fixture(scope="session")
def fuzz_server(
    tmp_path_factory: pytest.TempPathFactory,
    fuzz_portal: BlockingPortal,
    disable_rate_limiters: None,
) -> Iterator[tuple[Any, str]]:
    logging_config = LoggingConfigModel(
        level="ERROR",
        log_file=None,
        rotation=None,
        retention=1,
        colorize=False,
    )

    # Point the server data directory at a throwaway temp directory so fuzzing
    # (including the unguarded asset upload endpoint) never reads from or writes to the
    # real ./data/server directory.
    server_data_directory = tmp_path_factory.mktemp("fuzz_server_data")

    services = build_server_services(
        server_config=ServerConfigModel(
            local_host="0.0.0.0",
            local_port=9999,
            remote_host_whitelist=[],
            remote_host_blacklist=[],
            server_header=None,
            # Only the extensions the tests load themselves: the ones installed in
            # `consortium/extensions` could contact outside services.
            disabled_extension_types="all",
        ),
        logging_config=logging_config,
        server_data_directory=server_data_directory,
    )

    server = Server(
        services=services,
        in_memory_admin_username="admin",
        in_memory_admin_password=SecretStr("admin"),
    )

    lifespan_stack = contextlib.AsyncExitStack()

    async def _start_and_authenticate() -> tuple[Any, str]:
        app = server._prepare_app()
        await server._server_startup_procedure()
        # Startup created admin/admin in the in-memory database, the test admin account.
        await create_test_accounts(
            services=services, usernames=("operator", "spectator")
        )
        await lifespan_stack.enter_async_context(app.router.lifespan_context(app))
        # The auth middleware guards every route (including /openapi.json), so a bearer
        # token is required both to load the schema and to make authorized fuzz requests.
        # `create_user` schedules a background task via `asyncio.create_task`, so it must run
        # inside a coroutine on the portal loop where a loop is running.
        user_account = (
            await services.user_accounts_service.authenticate_user_account_credentials(
                username="admin",
                password="admin",
            )
        )
        user = services.users_service.create_user(
            user_account=user_account,
        )
        return app, user.json_web_token.to_json()["access_token"]

    # Run the one and only startup on the shared portal loop.
    try:
        app, token = fuzz_portal.call(_start_and_authenticate)
        yield app, token
    finally:
        try:
            fuzz_portal.call(lifespan_stack.aclose)
        finally:
            with contextlib.suppress(Exception):
                fuzz_portal.call(server._server_shutdown_procedure)
            shutil.rmtree(server_data_directory, ignore_errors=True)


@pytest.fixture(scope="session")
def fuzz_auth_headers(fuzz_server: tuple[Any, str]) -> dict[str, str]:
    _app, token = fuzz_server
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture(scope="session")
def fuzz_api_schema(
    fuzz_server: tuple[Any, str],
    patch_schemathesis_asgi_client: None,
):
    app, token = fuzz_server
    api_schema = schemathesis.openapi.from_asgi(
        "/openapi.json",
        app,
        headers={"Authorization": f"Bearer {token}"},
    )
    # Exclude endpoints that would corrupt the shared authenticated session the whole suite
    # relies on. `POST /api/logout` invalidates the bearer token used for every other
    # request, and `POST /api/user-accounts` mutates the seeded account list. `path_regex`
    # is anchored so only these exact operations are dropped (not the parameterised
    # `/api/logout/user/{user_id}` style routes, which are guarded by a path parameter and
    # therefore safe to fuzz). Every other mutating endpoint is addressed by a path
    # parameter, and the random UUID4s Hypothesis generates never collide with seeded
    # resources, so those remain safe to fuzz.
    api_schema = api_schema.exclude(method="POST", path_regex=r"^/api/logout$")
    api_schema = api_schema.exclude(method="POST", path_regex=r"^/api/user-accounts$")
    return api_schema
