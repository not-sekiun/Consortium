import io
import uuid

import pytest

from consortium.api.models.enums import StageSourceType, StageStatus
from consortium.api.models.stage_models import StageModel
from consortium.server.database.stages_database import StagesDatabase
from consortium.server.exceptions.infrastructure_exceptions.database_exceptions import (
    BaseDatabaseError,
)
from consortium.server.server_services import ServerServices
from tests.api_tests.utils import create_listener_from_template, validate_response

pytestmark = pytest.mark.anyio


@pytest.fixture
async def delete_stages_after_test(services: ServerServices):
    yield
    for stage in await services.staging.get_all():
        await services.staging.delete(stage_id=stage.stage_id)


@pytest.fixture
async def uploaded_asset_id(admin_client, services: ServerServices) -> str:
    response = await admin_client.post(
        "/api/assets",
        files={"file": ("stage.bin", io.BytesIO(b"staged-bytes"))},
        data={"is_directory": "false", "name": "stage.bin", "description": "stage src"},
    )
    assert response.status_code == 201, response.text
    asset_id = response.json()["resource_id"]
    yield asset_id
    await services.assets.delete(resource_id=asset_id)


@pytest.mark.usefixtures("delete_stages_after_test", "delete_listeners_after_test")
async def test_stages_crud_and_rbac(
    admin_client,
    operator_client,
    spectator_client,
    client,
    uploaded_asset_id: str,
    load_mock_listener_profiles,
):
    templates = (await admin_client.get("/api/listener-templates")).json()
    template = next(t for t in templates if t["label"] == "consortium.listeners.mock_1")
    listener = (
        await create_listener_from_template(
            admin_client=admin_client,
            listener_template_id=template["listener_template_id"],
        )
    ).json()
    listener_id = listener["listener_id"]

    create_body = {
        "source_type": str(StageSourceType.ASSET),
        "resource_id": uploaded_asset_id,
        "key": f"/updates/{uuid.uuid4().hex[:8]}.bin",
        "name": "API Stage",
        "description": "Created via API",
        "allowed_listener_ids": [listener_id],
        "max_downloads": 2,
        "enabled": True,
        "stage_data": {"env": "test"},
    }

    if client in (admin_client, operator_client):
        created = validate_response(
            test_response=await client.post("/api/stages", json=create_body),
            expected_model=StageModel,
            expected_status_code=201,
            validator_function=lambda r: (
                r.json()["key"] == create_body["key"].lstrip("/")
                and r.json()["status"] == str(StageStatus.ACTIVE)
                and r.json()["allowed_listener_ids"] == [listener_id]
                and r.json()["max_downloads"] == 2
                and r.json()["stage_data"] == {"env": "test"}
            ),
        ).json()
        stage_id = created["stage_id"]

        validate_response(
            test_response=await client.get("/api/stages"),
            expected_model=list[StageModel],
            expected_status_code=200,
            validator_function=lambda r: any(
                s["stage_id"] == stage_id for s in r.json()
            ),
        )
        validate_response(
            test_response=await client.get(f"/api/stages/{stage_id}"),
            expected_model=StageModel,
            expected_status_code=200,
            validator_function=lambda r: r.json() == created,
        )

        # Spectator can read stages created by admin/operator.
        validate_response(
            test_response=await spectator_client.get(f"/api/stages/{stage_id}"),
            expected_model=StageModel,
            expected_status_code=200,
            validator_function=lambda r: r.json() == created,
        )

        # PATCH omitting nullable fields keeps them; passing explicit null clears them.
        validate_response(
            test_response=await client.patch(
                f"/api/stages/{stage_id}",
                json={"name": "Renamed Stage", "enabled": False},
            ),
            expected_model=StageModel,
            expected_status_code=200,
            validator_function=lambda r: (
                r.json()["name"] == "Renamed Stage"
                and r.json()["key"] == created["key"]
                and r.json()["max_downloads"] == 2
                and r.json()["allowed_listener_ids"] == [listener_id]
                and r.json()["status"] == str(StageStatus.DISABLED)
            ),
        )
        validate_response(
            test_response=await client.patch(
                f"/api/stages/{stage_id}",
                json={
                    "key": None,
                    "allowed_listener_ids": None,
                    "max_downloads": None,
                    "enabled": True,
                },
            ),
            expected_model=StageModel,
            expected_status_code=200,
            validator_function=lambda r: (
                r.json()["key"] is None
                and r.json()["allowed_listener_ids"] is None
                and r.json()["max_downloads"] is None
                and r.json()["status"] == str(StageStatus.ACTIVE)
            ),
        )

        delete_response = await client.delete(f"/api/stages/{stage_id}")
        assert delete_response.status_code == 204
        validate_response(
            test_response=await client.get(f"/api/stages/{stage_id}"),
            expected_error_code="STAGE_NOT_FOUND_ERROR",
            expected_status_code=404,
        )
    else:
        # Spectator can list but cannot create, update, or delete.
        validate_response(
            test_response=await client.get("/api/stages"),
            expected_model=list[StageModel],
            expected_status_code=200,
        )
        validate_response(
            test_response=await client.post("/api/stages", json=create_body),
            expected_error_code="FORBIDDEN_ERROR",
            expected_status_code=403,
        )
        existing = (await admin_client.post("/api/stages", json=create_body)).json()
        validate_response(
            test_response=await client.patch(
                f"/api/stages/{existing['stage_id']}",
                json={"name": "Nope"},
            ),
            expected_error_code="FORBIDDEN_ERROR",
            expected_status_code=403,
        )
        validate_response(
            test_response=await client.delete(f"/api/stages/{existing['stage_id']}"),
            expected_error_code="FORBIDDEN_ERROR",
            expected_status_code=403,
        )


@pytest.mark.usefixtures("delete_stages_after_test")
async def test_stages_error_responses(admin_client, uploaded_asset_id: str):
    missing_id = str(uuid.uuid4())

    validate_response(
        test_response=await admin_client.post(
            "/api/stages",
            json={
                "source_type": str(StageSourceType.ASSET),
                "resource_id": missing_id,
            },
        ),
        expected_error_code="RESOURCE_NOT_FOUND_ERROR",
        expected_status_code=404,
    )
    validate_response(
        test_response=await admin_client.post(
            "/api/stages",
            json={
                "source_type": str(StageSourceType.ASSET),
                "resource_id": uploaded_asset_id,
                "allowed_listener_ids": [missing_id],
            },
        ),
        expected_error_code="LISTENER_NOT_FOUND_ERROR",
        expected_status_code=404,
    )
    validate_response(
        test_response=await admin_client.post(
            "/api/stages",
            json={
                "source_type": str(StageSourceType.ASSET),
                "resource_id": uploaded_asset_id,
                "allowed_listener_ids": [],
            },
        ),
        expected_error_code="INVALID_STAGE_ALLOWED_LISTENERS_ERROR",
        expected_status_code=422,
    )
    validate_response(
        test_response=await admin_client.post(
            "/api/stages",
            json={
                "source_type": str(StageSourceType.ASSET),
                "resource_id": uploaded_asset_id,
                "key": "../bad",
            },
        ),
        expected_error_code="INVALID_STAGE_KEY_ERROR",
        expected_status_code=422,
    )
    validate_response(
        test_response=await admin_client.post(
            "/api/stages",
            json={
                "source_type": str(StageSourceType.ASSET),
                "resource_id": uploaded_asset_id,
                "max_downloads": 0,
            },
        ),
        expected_error_code="INVALID_STAGE_MAX_DOWNLOADS_ERROR",
        expected_status_code=422,
    )

    first = (
        await admin_client.post(
            "/api/stages",
            json={
                "source_type": str(StageSourceType.ASSET),
                "resource_id": uploaded_asset_id,
                "key": "dup-key",
            },
        )
    ).json()
    validate_response(
        test_response=await admin_client.post(
            "/api/stages",
            json={
                "source_type": str(StageSourceType.ASSET),
                "resource_id": uploaded_asset_id,
                "key": "dup-key",
            },
        ),
        expected_error_code="DUPLICATE_STAGE_KEY_ERROR",
        expected_status_code=409,
    )

    validate_response(
        test_response=await admin_client.get("/api/stages/not-a-uuid"),
        expected_error_code="INVALID_UUID_ERROR",
        expected_status_code=422,
    )
    validate_response(
        test_response=await admin_client.get(f"/api/stages/{missing_id}"),
        expected_error_code="STAGE_NOT_FOUND_ERROR",
        expected_status_code=404,
    )
    validate_response(
        test_response=await admin_client.patch(
            f"/api/stages/{first['stage_id']}",
            json={"allowed_listener_ids": [missing_id]},
        ),
        expected_error_code="LISTENER_NOT_FOUND_ERROR",
        expected_status_code=404,
    )
    validate_response(
        test_response=await admin_client.delete(f"/api/stages/{missing_id}"),
        expected_error_code="STAGE_NOT_FOUND_ERROR",
        expected_status_code=404,
    )


@pytest.mark.parametrize(
    ("database_method", "method", "path", "body"),
    [
        ("get_all", "GET", "/api/stages", None),
        ("find", "GET", "/api/stages/{stage_id}", None),
        ("find", "PATCH", "/api/stages/{stage_id}", {"name": "Renamed"}),
        ("delete", "DELETE", "/api/stages/{stage_id}", None),
        ("create", "POST", "/api/stages", {"source_type": str(StageSourceType.ASSET)}),
    ],
)
async def test_database_failures_answer_a_bare_500(
    admin_client,
    uploaded_asset_id: str,
    monkeypatch: pytest.MonkeyPatch,
    database_method: str,
    method: str,
    path: str,
    body: dict | None,
):
    if method == "POST":
        body = body | {"resource_id": uploaded_asset_id}

    async def _fail(*args, **kwargs):
        raise BaseDatabaseError(message="injected database detail")

    monkeypatch.setattr(StagesDatabase, database_method, _fail)

    response = await admin_client.request(
        method, path.format(stage_id=uuid.uuid4()), json=body
    )

    assert response.status_code == 500, response.text
    assert "injected" not in response.text
