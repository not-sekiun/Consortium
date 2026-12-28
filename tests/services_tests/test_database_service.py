import pathlib
import uuid
from unittest.mock import AsyncMock

import pytest
from loguru import logger
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from consortium.framework.service_exceptions.database_service_exceptions import (
    DatabaseNotStartedError,
    DatabaseOperationError,
    ExtensionStoreInvalidIdentifierError,
    ExtensionStoreValueNotSerializableError,
)
from consortium.server.exceptions.infrastructure_exceptions.database_exceptions import (
    BaseDatabaseError,
)
from consortium.server.models.logging_models import LoggingConfigModel
from consortium.server.models.server_models import (
    DatabaseConfigModel,
    ExtensionsConfigModel,
    InMemoryAdminConfigModel,
    ServerConfigModel,
)
from consortium.server.server import Server
from consortium.server.server_services import build_server_services
from consortium.server.services.database_service import DatabaseService
from consortium.server.services.extension_database_service import (
    ExtensionDatabaseService,
)
from consortium.server.services.extension_store_service import ExtensionStoreService
from consortium.server.services.server_config_service import ServerConfigService
from tests.services_tests.mocks.plugins.mock_plugin_valid.plugin import Plugin

_API_MOCKS = pathlib.Path(__file__).parents[1] / "api_tests" / "mocks"


def _make_database_service(database_url: str | None = None) -> DatabaseService:
    server_config_service = ServerConfigService(
        server_config=ServerConfigModel(
            local_host="127.0.0.1",
            local_port=0,
            remote_host_whitelist=[],
            remote_host_blacklist=[],
            server_header=None,
            database=DatabaseConfigModel(url=database_url),
        )
    )
    return DatabaseService(
        server_config_service=server_config_service, show_query_values=False
    )


@pytest.fixture
async def database_service():
    service = _make_database_service()
    await service.start()
    try:
        yield service
    finally:
        await service.stop()


@pytest.fixture
async def store_service(database_service):
    return ExtensionStoreService(database_service)


# --- Lifecycle ---


@pytest.mark.anyio
async def test_database_service_lifecycle_and_not_started_errors():
    service = _make_database_service()
    assert not service.is_started
    assert str(service) == "Database Service"
    assert repr(service) == "DatabaseService(started=False)"

    with pytest.raises(DatabaseNotStartedError):
        _ = service.engine
    with pytest.raises(DatabaseNotStartedError):
        await ExtensionStoreService(service).get("ns", "col", "k")
    with pytest.raises(DatabaseNotStartedError):
        service.session_factory()
    with pytest.raises(DatabaseNotStartedError):
        service.session_factory.begin()

    # Stopping before start is a no-op.
    await service.stop()

    await service.start()
    assert service.is_started
    assert repr(service) == "DatabaseService(started=True)"
    engine = service.engine
    assert isinstance(engine, AsyncEngine)

    # Starting twice is a no-op and keeps the same engine.
    await service.start()
    assert service.engine is engine

    await service.stop()
    assert not service.is_started
    with pytest.raises(DatabaseNotStartedError):
        _ = service.engine
    with pytest.raises(DatabaseNotStartedError):
        await ExtensionStoreService(service).put("ns", "col", "k", 1)


# --- extension store CRUD ---


@pytest.mark.anyio
async def test_extension_store_crud_and_none_value(
    store_service: ExtensionStoreService,
):
    sentinel = object()
    assert await store_service.get("p1", "settings", "missing", sentinel) is sentinel
    assert await store_service.get("p1", "settings", "missing") is None

    # Storing None must be distinguishable from a missing entry.
    await store_service.put("p1", "settings", "nullable", None)
    assert await store_service.get("p1", "settings", "nullable", sentinel) is None

    payload = {"nested": [1, True, "text", 3.5, None]}
    await store_service.put("p1", "settings", "cfg", payload)
    assert await store_service.get("p1", "settings", "cfg") == payload

    # Overwrite updates existing value.
    await store_service.put("p1", "settings", "cfg", {"v": 2})
    assert await store_service.get("p1", "settings", "cfg") == {"v": 2}

    assert await store_service.delete("p1", "settings", "cfg") is True
    assert await store_service.delete("p1", "settings", "cfg") is False
    assert await store_service.get("p1", "settings", "cfg", sentinel) is sentinel


@pytest.mark.anyio
async def test_extension_store_collections_prefix_and_clearing(
    store_service: ExtensionStoreService,
):
    await store_service.put("p1", "items", "user_1", {"n": 1})
    await store_service.put("p1", "items", "user_2", {"n": 2})
    await store_service.put("p1", "items", "user%x", {"n": 3})
    await store_service.put("p1", "items", "other_1", {"n": 4})
    await store_service.put("p1", "cache", "k", "v")

    assert await store_service.list_collections("p1") == [
        "cache",
        "items",
    ]

    all_items = await store_service.get_all("p1", "items")
    assert list(all_items.keys()) == ["other_1", "user%x", "user_1", "user_2"]

    # Prefix with SQL LIKE wildcard characters must be matched literally.
    assert await store_service.get_all("p1", "items", "user_") == {
        "user_1": {"n": 1},
        "user_2": {"n": 2},
    }
    assert await store_service.get_all("p1", "items", "user%") == {
        "user%x": {"n": 3},
    }

    deleted = await store_service.clear_collection("p1", "items")
    assert deleted == 4
    assert await store_service.get_all("p1", "items") == {}
    assert await store_service.list_collections("p1") == ["cache"]

    removed = await store_service.delete_namespace("p1")
    assert removed == 1
    assert await store_service.list_collections("p1") == []


# --- Validation & error wrapping ---


@pytest.mark.anyio
@pytest.mark.parametrize("bad_ident", ["", "a" * 256, 123, None])
async def test_extension_store_rejects_invalid_identifiers(
    store_service: ExtensionStoreService, bad_ident
):
    with pytest.raises(ExtensionStoreInvalidIdentifierError):
        await store_service.get(bad_ident, "col", "k")
    with pytest.raises(ExtensionStoreInvalidIdentifierError):
        await store_service.get("ns", bad_ident, "k")
    with pytest.raises(ExtensionStoreInvalidIdentifierError):
        await store_service.get("ns", "col", bad_ident)
    with pytest.raises(ExtensionStoreInvalidIdentifierError):
        await store_service.put("ns", "col", bad_ident, 1)
    with pytest.raises(ExtensionStoreInvalidIdentifierError):
        await store_service.delete("ns", "col", bad_ident)
    with pytest.raises(ExtensionStoreInvalidIdentifierError):
        await store_service.get_all("ns", bad_ident)
    with pytest.raises(ExtensionStoreInvalidIdentifierError):
        await store_service.list_collections(bad_ident)
    with pytest.raises(ExtensionStoreInvalidIdentifierError):
        await store_service.clear_collection("ns", bad_ident)
    with pytest.raises(ExtensionStoreInvalidIdentifierError):
        await store_service.delete_namespace(bad_ident)


@pytest.mark.anyio
@pytest.mark.parametrize("bad_value", [object(), float("nan"), float("inf"), {1, 2}])
async def test_extension_store_rejects_non_json_values(
    store_service: ExtensionStoreService, bad_value
):
    with pytest.raises(ExtensionStoreValueNotSerializableError):
        await store_service.put("ns", "col", "k", bad_value)


@pytest.mark.anyio
async def test_extension_store_wraps_database_errors(
    store_service: ExtensionStoreService, monkeypatch
):
    monkeypatch.setattr(
        store_service._store,
        "get",
        AsyncMock(side_effect=BaseDatabaseError("boom")),
    )
    with pytest.raises(DatabaseOperationError, match="boom") as exc_info:
        await store_service.get("ns", "col", "k")
    assert isinstance(exc_info.value.__cause__, BaseDatabaseError)


# --- ExtensionDatabaseService facade & isolation ---


@pytest.mark.anyio
async def test_extension_database_service_isolates_namespaces_and_exposes_engine(
    database_service: DatabaseService, store_service: ExtensionStoreService
):
    store_a = store_service.for_extension(extension_label="acme.extension_a")
    store_b = store_service.for_extension(extension_label="acme.extension_b")

    assert store_a.namespace == "acme.extension_a"
    assert store_b.namespace == "acme.extension_b"
    for forbidden in (
        "start",
        "stop",
        "session_factory",
        "extension_store_delete_namespace",
        "get_namespace",
        "delete_namespace",
    ):
        assert not hasattr(store_a, forbidden)

    await store_a.put("state", "token", "secret-a")
    await store_b.put("state", "token", "secret-b")

    assert await store_a.get("state", "token") == "secret-a"
    assert await store_b.get("state", "token") == "secret-b"

    assert await store_a.delete("state", "token") is True
    assert await store_a.get("state", "token") is None
    assert await store_b.get("state", "token") == "secret-b"

    await store_a.put("c1", "k", 1)
    assert await store_a.list_collections() == ["c1"]
    assert await store_b.list_collections() == ["state"]
    assert await store_a.clear_collection("state") == 0
    assert await store_b.get_all("state") == {"token": "secret-b"}

    # Raw engine escape hatch works.
    assert store_a.engine is database_service.engine
    async with store_a.engine.connect() as conn:
        result = await conn.execute(text("SELECT 1"))
        assert result.scalar_one() == 1


@pytest.mark.anyio
async def test_extension_store_persists_across_database_restart(tmp_path):
    db_file = tmp_path / "persisted.sqlite"
    db_url = f"sqlite+aiosqlite:///{db_file.as_posix()}"

    first = _make_database_service(database_url=db_url)
    await first.start()
    try:
        store = ExtensionStoreService(database_service=first).for_extension(
            extension_label="acme.persisted"
        )
        await store.put("history", "last_run", {"ok": True})
    finally:
        await first.stop()

    second = _make_database_service(database_url=db_url)
    await second.start()
    try:
        store = ExtensionStoreService(database_service=second).for_extension(
            extension_label="acme.persisted"
        )
        assert await store.get("history", "last_run") == {"ok": True}
    finally:
        await second.stop()


# --- Binding, build_server_services, and Server lifecycle ---


def _build_services(tmp_path):
    return build_server_services(
        server_config=ServerConfigModel(
            local_host="127.0.0.1",
            local_port=0,
            remote_host_whitelist=[],
            remote_host_blacklist=[],
            server_header=None,
        ),
        logging_config=LoggingConfigModel(),
        log_color=False,
        server_data_directory=tmp_path,
    )


def test_extension_services_carry_a_database_scoped_to_the_extension(tmp_path):
    services = _build_services(tmp_path=tmp_path)

    extension_a = services.to_extension_services(extension_label="acme.a")
    extension_b = services.to_extension_services(extension_label="acme.b")

    assert isinstance(extension_a.extension_database_service, ExtensionDatabaseService)
    assert extension_a.extension_database_service.namespace == "acme.a"
    assert extension_b.extension_database_service.namespace == "acme.b"
    # Extensions get only their scoped handle, never the server-wide services.
    for server_only in ("database_service", "extension_store_service"):
        assert not hasattr(extension_a, server_only)


@pytest.mark.anyio
@pytest.mark.parametrize("binding", ["loader", "registration"])
async def test_a_plugin_database_is_bound_automatically(tmp_path, binding):
    services = _build_services(tmp_path=tmp_path)

    if binding == "loader":
        plugin = await services.extensions_service.load_extension_from_directory(
            directory=Plugin.root_directory
        )
    else:
        plugin = Plugin()
        await services.extensions_service.load_extension(
            loaded=plugin, kind=services.plugin_kind
        )

    assert plugin.services.extension_database_service.namespace == plugin.label


@pytest.mark.anyio
async def test_the_objects_of_a_template_share_its_database_namespace(tmp_path):
    services = _build_services(tmp_path=tmp_path)
    await services.extensions_service.load_extension_from_directory(
        directory=_API_MOCKS / "mock_handler_1"
    )
    agent_template = await services.extensions_service.load_extension_from_directory(
        directory=_API_MOCKS / "mock_agent_1", kind=services.agent_template_kind
    )
    listener_template = await services.extensions_service.load_extension_from_directory(
        directory=_API_MOCKS / "mock_listener_1", kind=services.listener_template_kind
    )

    generator = agent_template.create_agent_generator(parameters={})
    agent_objects = [
        agent_template,
        generator,
        *generator.agent_generator_build_steps,
    ]
    for agent_object in agent_objects:
        assert (
            agent_object.services.extension_database_service.namespace
            == agent_template.label
        )
    listener = listener_template.create_listener(
        parameters={
            name: option.default_value
            for name, option in listener_template.options.items()
        }
    )
    for listener_object in (
        listener_template,
        listener,
    ):
        assert (
            listener_object.services.extension_database_service.namespace
            == listener_template.label
        )


# What a query was given can be a password or anything an extension stores. A failed query
# must not show it in any log, whoever logs the error, unless the server is told to.
@pytest.mark.anyio
@pytest.mark.parametrize("persistent", [False, True])
@pytest.mark.parametrize("log_variables", [False, True])
async def test_a_failed_query_logs_its_values_only_when_told_to(
    tmp_path, persistent, log_variables
):
    # Not a literal: a traceback quotes the lines of this test.
    secret = uuid.uuid4().hex
    log_file = tmp_path / "server.log"
    database_file = tmp_path / "server.sqlite"
    services = build_server_services(
        server_config=ServerConfigModel(
            local_host="127.0.0.1",
            local_port=0,
            database=DatabaseConfigModel(
                url=f"sqlite+aiosqlite:///{database_file.as_posix()}"
                if persistent
                else None
            ),
        ),
        logging_config=LoggingConfigModel(
            log_file=str(log_file), log_traceback_variables=log_variables
        ),
        log_color=False,
        server_data_directory=tmp_path,
    )
    store = services.to_extension_services(
        extension_label="acme.logged"
    ).extension_database_service
    await services.database_service.start()
    try:
        async with services.database_service.engine.begin() as connection:
            await connection.execute(text("DROP TABLE extension_store_entries"))
        with pytest.raises(DatabaseOperationError) as raised:
            await store.get("state", secret)
        logger.opt(exception=raised.value).error("An extension failed")
    finally:
        await services.database_service.stop()
        await logger.complete()

    logged = log_file.read_text(encoding="utf-8")
    assert "An extension failed" in logged
    assert (secret in logged) is log_variables
    # In the error itself too, not only as a variable of the traceback.
    query_error = raised.value.__cause__.__cause__
    assert (secret in str(query_error)) is log_variables


@pytest.mark.anyio
async def test_server_startup_and_shutdown_manage_database_lifecycle(tmp_path):
    services = build_server_services(
        server_config=ServerConfigModel(
            local_host="127.0.0.1",
            local_port=0,
            remote_host_whitelist=[],
            remote_host_blacklist=[],
            server_header=None,
            database=DatabaseConfigModel(
                in_memory_admin=InMemoryAdminConfigModel(
                    username="root", password=SecretStr("root-secret")
                )
            ),
            extensions=ExtensionsConfigModel(disabled_types="all"),
        ),
        logging_config=LoggingConfigModel(),
        log_color=False,
        server_data_directory=tmp_path,
    )
    assert not services.database_service.is_started

    server = Server(services=services)
    server._prepare_app()
    await server._server_startup_procedure()
    try:
        assert services.database_service.is_started
        assert services.database_service.is_in_memory
        roles = await services.authorization_service.get_all_roles()
        assert {role.name for role in roles} == {"ADMIN", "OPERATOR", "SPECTATOR"}
        # An in-memory database gets the configured admin account.
        [account] = await services.user_accounts_service.get_all_user_accounts()
        assert (account.username, account.role.name) == ("root", "ADMIN")
        await services.user_accounts_service.authenticate_user_account_credentials(
            username="root", password="root-secret"
        )
    finally:
        await server._server_shutdown_procedure()

    assert not services.database_service.is_started


@pytest.mark.anyio
async def test_server_startup_warns_when_a_persistent_database_has_no_accounts(
    tmp_path,
):
    services = build_server_services(
        server_config=ServerConfigModel(
            local_host="127.0.0.1",
            local_port=0,
            database=DatabaseConfigModel(
                url=f"sqlite+aiosqlite:///{(tmp_path / 'consortium.db').as_posix()}"
            ),
            extensions=ExtensionsConfigModel(disabled_types="all"),
        ),
        logging_config=LoggingConfigModel(),
        log_color=False,
        server_data_directory=tmp_path,
    )
    server = Server(services=services)
    warnings: list[str] = []
    sink_id = logger.add(lambda message: warnings.append(str(message)), level="WARNING")
    server._prepare_app()
    try:
        await server._server_startup_procedure()
        assert not services.database_service.is_in_memory
        assert await services.user_accounts_service.get_all_user_accounts() == []
        assert any("No user accounts exist" in warning for warning in warnings)
    finally:
        logger.remove(sink_id)
        await server._server_shutdown_procedure()


# --- Scoped handles & server-only operations ---


@pytest.mark.anyio
async def test_server_only_operations_and_for_extension_validation(
    store_service: ExtensionStoreService,
):
    with pytest.raises(ExtensionStoreInvalidIdentifierError):
        store_service.for_extension(extension_label="")
    with pytest.raises(ExtensionStoreInvalidIdentifierError):
        store_service.for_extension(extension_label=None)  # type: ignore[arg-type]

    a = store_service.for_extension(extension_label="acme.a")
    b = store_service.for_extension(extension_label="acme.b")
    await a.put("c", "k", 1)
    await b.put("c", "k", 2)
    assert await store_service.list_namespaces() == ["acme.a", "acme.b"]
    assert await store_service.delete_namespace("acme.a") == 1
    assert await store_service.list_namespaces() == ["acme.b"]
    assert await b.get("c", "k") == 2

    for forbidden in ("delete_namespace", "list_namespaces"):
        assert not hasattr(b, forbidden)


@pytest.mark.anyio
async def test_get_all_rejects_non_string_key_prefix(
    store_service: ExtensionStoreService,
):
    with pytest.raises(ExtensionStoreInvalidIdentifierError):
        await store_service.get_all("ns", "col", 123)  # type: ignore[arg-type]


@pytest.mark.anyio
async def test_file_backed_sqlite_enables_wal_busy_timeout_and_foreign_keys(tmp_path):
    db_path = tmp_path / "consortium.db"
    service = _make_database_service(
        database_url=f"sqlite+aiosqlite:///{db_path.as_posix()}"
    )
    await service.start()
    try:
        async with service.engine.connect() as conn:
            foreign_keys = (
                await conn.execute(text("PRAGMA foreign_keys"))
            ).scalar_one()
            busy_timeout = (
                await conn.execute(text("PRAGMA busy_timeout"))
            ).scalar_one()
            journal_mode = (
                await conn.execute(text("PRAGMA journal_mode"))
            ).scalar_one()

        assert foreign_keys == 1
        assert busy_timeout == 5000
        assert journal_mode.lower() == "wal"
    finally:
        await service.stop()


@pytest.mark.anyio
async def test_in_memory_sqlite_enables_busy_timeout_and_foreign_keys(
    database_service: DatabaseService,
):
    async with database_service.engine.connect() as conn:
        foreign_keys = (await conn.execute(text("PRAGMA foreign_keys"))).scalar_one()
        busy_timeout = (await conn.execute(text("PRAGMA busy_timeout"))).scalar_one()
        journal_mode = (await conn.execute(text("PRAGMA journal_mode"))).scalar_one()

    assert foreign_keys == 1
    assert busy_timeout == 5000
    assert journal_mode.lower() == "memory"
