import shutil
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from consortium.framework.plugins.base_plugin import BasePlugin
from consortium.server.exceptions.database_exceptions.base_database_exception import (
    BaseDatabaseError,
)
from consortium.server.exceptions.service_exceptions.database_service_exceptions import (
    DatabaseNotStartedError,
    DatabaseOperationError,
    PluginStoreInvalidIdentifierError,
    PluginStoreValueNotSerializableError,
)
from consortium.server.models.logging_models import LoggingConfigModel
from consortium.server.models.server_models import ServerConfigModel
from consortium.server.server import Server
from consortium.server.server_services import build_server_services
from consortium.server.services.authorization_service import AuthorizationService
from consortium.server.services.database_service import DatabaseService
from consortium.server.services.paths_service import PathsService
from consortium.server.services.plugin_database_service import PluginDatabaseService
from consortium.server.services.server_config_service import ServerConfigService
from tests.services_tests.mocks.plugins.mock_plugin_valid.plugin import Plugin


def _make_server_data_dir(tmp_path):
    tmp_path.mkdir(parents=True, exist_ok=True)
    default_paths = PathsService()
    for source in (
        default_paths.user_accounts_json_file,
        default_paths.role_permissions_json_file,
    ):
        shutil.copy2(source, tmp_path / source.name)
    return tmp_path


def _make_database_service(
    tmp_path, database_url: str | None = None
) -> DatabaseService:
    data_dir = _make_server_data_dir(tmp_path)
    paths_service = PathsService(server_data_directory=data_dir)
    paths_service._run_preflight_path_validations()
    authorization_service = AuthorizationService(
        role_permissions_json_file=paths_service.role_permissions_json_file
    )
    authorization_service.load_server_role_permissions()
    server_config_service = ServerConfigService(
        server_config=ServerConfigModel(
            local_host="127.0.0.1",
            local_port=0,
            remote_host_whitelist=[],
            remote_host_blacklist=[],
            server_header=None,
            database=database_url,
        )
    )
    return DatabaseService(
        server_config_service=server_config_service,
        paths_service=paths_service,
        authorization_service=authorization_service,
    )


def _make_fake_plugin(label: str) -> BasePlugin:
    return SimpleNamespace(label=label, name=label, plugin_id="fake-id")  # type: ignore[return-value]


@pytest.fixture
async def database_service(tmp_path):
    service = _make_database_service(tmp_path)
    await service.start()
    try:
        yield service
    finally:
        await service.stop()


# --- Lifecycle ---


@pytest.mark.anyio
async def test_database_service_lifecycle_and_not_started_errors(tmp_path):
    service = _make_database_service(tmp_path)
    assert not service.is_started
    assert str(service) == "Database Service"
    assert repr(service) == "DatabaseService(started=False)"

    with pytest.raises(DatabaseNotStartedError):
        _ = service.engine
    with pytest.raises(DatabaseNotStartedError):
        await service.plugin_store_get("ns", "col", "k")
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
        await service.plugin_store_put("ns", "col", "k", 1)


# --- Plugin store CRUD ---


@pytest.mark.anyio
async def test_plugin_store_crud_and_none_value(database_service: DatabaseService):
    sentinel = object()
    assert (
        await database_service.plugin_store_get("p1", "settings", "missing", sentinel)
        is sentinel
    )
    assert await database_service.plugin_store_get("p1", "settings", "missing") is None

    # Storing None must be distinguishable from a missing entry.
    await database_service.plugin_store_put("p1", "settings", "nullable", None)
    assert (
        await database_service.plugin_store_get("p1", "settings", "nullable", sentinel)
        is None
    )

    payload = {"nested": [1, True, "text", 3.5, None]}
    await database_service.plugin_store_put("p1", "settings", "cfg", payload)
    assert await database_service.plugin_store_get("p1", "settings", "cfg") == payload

    # Overwrite updates existing value.
    await database_service.plugin_store_put("p1", "settings", "cfg", {"v": 2})
    assert await database_service.plugin_store_get("p1", "settings", "cfg") == {"v": 2}

    assert await database_service.plugin_store_delete("p1", "settings", "cfg") is True
    assert await database_service.plugin_store_delete("p1", "settings", "cfg") is False
    assert (
        await database_service.plugin_store_get("p1", "settings", "cfg", sentinel)
        is sentinel
    )


@pytest.mark.anyio
async def test_plugin_store_collections_prefix_and_clearing(
    database_service: DatabaseService,
):
    await database_service.plugin_store_put("p1", "items", "user_1", {"n": 1})
    await database_service.plugin_store_put("p1", "items", "user_2", {"n": 2})
    await database_service.plugin_store_put("p1", "items", "user%x", {"n": 3})
    await database_service.plugin_store_put("p1", "items", "other_1", {"n": 4})
    await database_service.plugin_store_put("p1", "cache", "k", "v")

    assert await database_service.plugin_store_list_collections("p1") == [
        "cache",
        "items",
    ]

    all_items = await database_service.plugin_store_get_all("p1", "items")
    assert list(all_items.keys()) == ["other_1", "user%x", "user_1", "user_2"]

    # Prefix with SQL LIKE wildcard characters must be matched literally.
    assert await database_service.plugin_store_get_all("p1", "items", "user_") == {
        "user_1": {"n": 1},
        "user_2": {"n": 2},
    }
    assert await database_service.plugin_store_get_all("p1", "items", "user%") == {
        "user%x": {"n": 3},
    }

    deleted = await database_service.plugin_store_clear_collection("p1", "items")
    assert deleted == 4
    assert await database_service.plugin_store_get_all("p1", "items") == {}
    assert await database_service.plugin_store_list_collections("p1") == ["cache"]

    removed = await database_service.plugin_store_delete_namespace("p1")
    assert removed == 1
    assert await database_service.plugin_store_list_collections("p1") == []


# --- Validation & error wrapping ---


@pytest.mark.anyio
@pytest.mark.parametrize("bad_ident", ["", "a" * 256, 123, None])
async def test_plugin_store_rejects_invalid_identifiers(
    database_service: DatabaseService, bad_ident
):
    with pytest.raises(PluginStoreInvalidIdentifierError):
        await database_service.plugin_store_get(bad_ident, "col", "k")
    with pytest.raises(PluginStoreInvalidIdentifierError):
        await database_service.plugin_store_get("ns", bad_ident, "k")
    with pytest.raises(PluginStoreInvalidIdentifierError):
        await database_service.plugin_store_get("ns", "col", bad_ident)
    with pytest.raises(PluginStoreInvalidIdentifierError):
        await database_service.plugin_store_put("ns", "col", bad_ident, 1)
    with pytest.raises(PluginStoreInvalidIdentifierError):
        await database_service.plugin_store_delete("ns", "col", bad_ident)
    with pytest.raises(PluginStoreInvalidIdentifierError):
        await database_service.plugin_store_get_all("ns", bad_ident)
    with pytest.raises(PluginStoreInvalidIdentifierError):
        await database_service.plugin_store_list_collections(bad_ident)
    with pytest.raises(PluginStoreInvalidIdentifierError):
        await database_service.plugin_store_clear_collection("ns", bad_ident)
    with pytest.raises(PluginStoreInvalidIdentifierError):
        await database_service.plugin_store_delete_namespace(bad_ident)


@pytest.mark.anyio
@pytest.mark.parametrize("bad_value", [object(), float("nan"), float("inf"), {1, 2}])
async def test_plugin_store_rejects_non_json_values(
    database_service: DatabaseService, bad_value
):
    with pytest.raises(PluginStoreValueNotSerializableError):
        await database_service.plugin_store_put("ns", "col", "k", bad_value)


@pytest.mark.anyio
async def test_plugin_store_wraps_database_errors(
    database_service: DatabaseService, monkeypatch
):
    monkeypatch.setattr(
        database_service._plugin_store_database,
        "get",
        AsyncMock(side_effect=BaseDatabaseError("boom")),
    )
    with pytest.raises(DatabaseOperationError, match="boom") as exc_info:
        await database_service.plugin_store_get("ns", "col", "k")
    assert isinstance(exc_info.value.__cause__, BaseDatabaseError)


# --- PluginDatabaseService facade & isolation ---


@pytest.mark.anyio
async def test_plugin_database_service_isolates_namespaces_and_exposes_engine(
    database_service: DatabaseService,
):
    plugin_a = _make_fake_plugin("acme.plugin_a")
    plugin_b = _make_fake_plugin("acme.plugin_b")
    store_a = PluginDatabaseService(plugin=plugin_a, database_service=database_service)
    store_b = PluginDatabaseService(plugin=plugin_b, database_service=database_service)

    assert store_a.namespace == "acme.plugin_a"
    assert store_b.namespace == "acme.plugin_b"
    for forbidden in (
        "start",
        "stop",
        "session_factory",
        "plugin_store_delete_namespace",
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
async def test_plugin_store_persists_across_database_restart(tmp_path):
    db_file = tmp_path / "persisted.sqlite"
    db_url = f"sqlite+aiosqlite:///{db_file.as_posix()}"
    plugin = _make_fake_plugin("acme.persisted")

    first = _make_database_service(tmp_path / "run1", database_url=db_url)
    await first.start()
    try:
        store = PluginDatabaseService(plugin=plugin, database_service=first)
        await store.put("history", "last_run", {"ok": True})
    finally:
        await first.stop()

    second = _make_database_service(tmp_path / "run2", database_url=db_url)
    await second.start()
    try:
        store = PluginDatabaseService(plugin=plugin, database_service=second)
        assert await store.get("history", "last_run") == {"ok": True}
    finally:
        await second.stop()


# --- Binding, build_server_services, and Server lifecycle ---


def test_unbound_plugin_database_raises():
    plugin = Plugin()
    with pytest.raises(RuntimeError, match=r"\.database"):
        _ = plugin.database


@pytest.mark.parametrize("binding", ["loader", "registration"])
def test_plugin_database_is_bound_automatically(tmp_path, binding):
    _make_server_data_dir(tmp_path)
    services = build_server_services(
        server_config=ServerConfigModel(
            local_host="127.0.0.1",
            local_port=0,
            remote_host_whitelist=[],
            remote_host_blacklist=[],
            server_header=None,
        ),
        logging_config=LoggingConfigModel(),
        server_data_directory=tmp_path,
    )
    assert not hasattr(services.to_component_services(), "database_service")

    if binding == "loader":
        plugin = services.plugins_service.get_plugin_from_directory(
            directory=Plugin.root_directory
        )
    else:
        plugin = Plugin()
        services.plugins_service.register_plugin(plugin=plugin)

    facade = plugin.database
    assert isinstance(facade, PluginDatabaseService)
    assert facade.namespace == plugin.label
    assert plugin.database is facade


@pytest.mark.anyio
async def test_server_startup_and_shutdown_manage_database_lifecycle(tmp_path):
    _make_server_data_dir(tmp_path)
    services = build_server_services(
        server_config=ServerConfigModel(
            local_host="127.0.0.1",
            local_port=0,
            remote_host_whitelist=[],
            remote_host_blacklist=[],
            server_header=None,
        ),
        logging_config=LoggingConfigModel(),
        server_data_directory=tmp_path,
    )
    assert not services.database_service.is_started

    server = Server(services=services)
    server._prepare_app()
    await server._server_startup_procedure()
    try:
        assert services.database_service.is_started
        accounts = await services.user_accounts_service.get_all_user_accounts()
        assert len(accounts) > 0
    finally:
        await server._server_shutdown_procedure()

    assert not services.database_service.is_started
