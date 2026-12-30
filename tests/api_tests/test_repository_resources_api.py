import io
from unittest.mock import AsyncMock

import pytest

from consortium.api.models.repository_models import (
    ArtifactModel,
    AssetModel,
    PayloadModel,
)
from consortium.server.exceptions.infrastructure_exceptions.database_exceptions import (
    BaseDatabaseError,
)
from tests.api_tests.utils import validate_response

pytestmark = pytest.mark.anyio

_RESOURCE_SPECS = [
    ("assets", list[AssetModel], AssetModel),
    ("artifacts", list[ArtifactModel], ArtifactModel),
    ("payloads", list[PayloadModel], PayloadModel),
]
_MISSING_UUID = "00000000-0000-4000-8000-000000000020"


async def _seed_resource(
    resource_kind: str, admin_client, services, mock_agent_template_ids
) -> tuple[str, dict]:
    if resource_kind == "assets":
        response = await admin_client.post(
            "/api/assets",
            data={"is_directory": "false"},
            files={"file": ("original.txt", io.BytesIO(b"hello world"), "text/plain")},
        )
        assert response.status_code == 201, response.text
        body = response.json()
        return body["resource_id"], body["data"]

    if resource_kind == "artifacts":
        artifact = await services.artifacts.create_file(
            content=b"artifact content",
            name="original.txt",
            description="original description",
        )
        body = await artifact.to_json()
        return body["resource_id"], body["data"]

    template_id = mock_agent_template_ids[0]
    template = (await admin_client.get(f"/api/agent-templates/{template_id}")).json()
    build_parameters = {
        name: opt["default_value"]
        for name, opt in template["options"].items()
        if opt["default_value"] is not None
    }
    payload = await services.payloads.create_file(
        agent_template_id=template_id,
        build_parameters=build_parameters,
        content=b"payload content",
        name="original.txt",
        description="original description",
    )
    body = await payload.to_json()
    return body["resource_id"], body["data"]


@pytest.mark.parametrize(("resource_kind", "all_model", "_item_model"), _RESOURCE_SPECS)
async def test_get_all_repository_resources(
    client, resource_kind, all_model, _item_model
):
    validate_response(
        test_response=await client.get(f"/api/{resource_kind}"),
        expected_model=all_model,
        expected_status_code=200,
    )


@pytest.mark.parametrize(
    ("resource_kind", "_all_model", "_item_model"), _RESOURCE_SPECS
)
async def test_get_repository_resource_by_unknown_id_returns_404(
    client, resource_kind, _all_model, _item_model
):
    validate_response(
        test_response=await client.get(f"/api/{resource_kind}/{_MISSING_UUID}"),
        expected_error_code="RESOURCE_NOT_FOUND_ERROR",
        expected_status_code=404,
    )


@pytest.mark.parametrize(
    ("resource_kind", "_all_model", "_item_model"), _RESOURCE_SPECS
)
@pytest.mark.parametrize(
    ("method", "suffix", "json_body"),
    [
        ("DELETE", f"/{_MISSING_UUID}", None),
        ("GET", f"/{_MISSING_UUID}/download", None),
        ("PATCH", f"/{_MISSING_UUID}", {"name": "new-name"}),
    ],
)
async def test_repository_resource_mutation_and_download_rbac(
    admin_client,
    operator_client,
    client,
    resource_kind,
    _all_model,
    _item_model,
    method,
    suffix,
    json_body,
):
    response = await client.request(
        method, f"/api/{resource_kind}{suffix}", json=json_body
    )
    if client in (admin_client, operator_client):
        validate_response(
            test_response=response,
            expected_error_code="RESOURCE_NOT_FOUND_ERROR",
            expected_status_code=404,
        )
    else:
        validate_response(
            test_response=response,
            expected_error_code="FORBIDDEN_ERROR",
            expected_status_code=403,
        )


@pytest.mark.parametrize(("resource_kind", "_all_model", "item_model"), _RESOURCE_SPECS)
async def test_update_repository_resource_updates_name_and_description_and_ignores_data(
    admin_client,
    services,
    mock_agent_template_ids,
    resource_kind,
    _all_model,
    item_model,
):
    resource_id, original_data = await _seed_resource(
        resource_kind, admin_client, services, mock_agent_template_ids
    )
    try:
        # Partial update leaves untouched fields intact.
        partial_resp = validate_response(
            test_response=await admin_client.patch(
                f"/api/{resource_kind}/{resource_id}",
                json={"description": "only description changed"},
            ),
            expected_model=item_model,
            expected_status_code=200,
        )
        assert partial_resp.json()["name"] == "original.txt"
        assert partial_resp.json()["description"] == "only description changed"

        # Full update mutates name & description while ignoring a forged `data` payload.
        # The forgery overwrites every stored key and adds a new one, so the check fails
        # whether the endpoint replaces `data` or merges into it.
        stored_keys = [key for key in original_data if not key.startswith("resolved_")]
        assert stored_keys, "seeded resource must carry stored data to forge"
        forged_data = {key: {"forged": True} for key in stored_keys}
        forged_data["spoofed"] = True
        update_resp = validate_response(
            test_response=await admin_client.patch(
                f"/api/{resource_kind}/{resource_id}",
                json={
                    "name": "renamed.txt",
                    "description": "updated description",
                    "data": forged_data,
                },
            ),
            expected_model=item_model,
            expected_status_code=200,
        )
        body = update_resp.json()
        assert body["name"] == "renamed.txt"
        assert body["description"] == "updated description"
        assert "spoofed" not in body["data"]
        for key in stored_keys:
            assert body["data"][key] == original_data[key]
    finally:
        await admin_client.delete(f"/api/{resource_kind}/{resource_id}")


@pytest.mark.parametrize("resource_kind", ["artifacts", "payloads"])
async def test_a_resource_refers_to_what_it_came_from_and_does_not_embed_it(
    admin_client, services, mock_agent, mock_agent_template_ids, resource_kind
):
    if resource_kind == "artifacts":
        artifact = await services.artifacts.create_file(
            content=b"artifact content",
            name="original.txt",
            agent_id=mock_agent["agent_id"],
        )
        resource_id = str(artifact.resource_id)
        origin = (
            await admin_client.get(f"/api/agents/{mock_agent['agent_id']}")
        ).json()
        key, fields = "resolved_agent", ("agent_id", "name", "agent_type")
    else:
        resource_id, _ = await _seed_resource(
            resource_kind, admin_client, services, mock_agent_template_ids
        )
        origin = (
            await admin_client.get(f"/api/agent-templates/{mock_agent_template_ids[0]}")
        ).json()
        key, fields = (
            "resolved_agent_template",
            ("agent_template_id", "label", "name"),
        )
    try:
        response = await admin_client.get(f"/api/{resource_kind}/{resource_id}")

        assert response.status_code == 200, response.text
        reference = {name: origin[name] for name in fields}
        assert response.json()["data"][key] == reference
        # The response model drops unknown fields, which events would still carry.
        repository = getattr(services, resource_kind)
        serialized = await repository.get(resource_id=resource_id).to_json()
        assert serialized["data"][key] == reference
    finally:
        await admin_client.delete(f"/api/{resource_kind}/{resource_id}")


# The database is replaced by one that fails, which no request can provoke. The update
# route stands for every repository route that maps the failure to a bare 500.
async def test_a_repository_database_failure_is_hidden_by_api(
    admin_client, services, monkeypatch
):
    resource_id, _ = await _seed_resource(
        "assets", admin_client, services, mock_agent_template_ids=None
    )
    try:
        with monkeypatch.context() as patch:
            patch.setattr(
                services.assets_repository._repository_database,
                "update",
                AsyncMock(
                    side_effect=BaseDatabaseError(message="Internal database fault.")
                ),
            )
            response = await admin_client.patch(
                f"/api/assets/{resource_id}", json={"name": "renamed.txt"}
            )

        validate_response(
            test_response=response,
            expected_error_code="INTERNAL_SERVER_ERROR",
            expected_status_code=500,
        )
        assert "Internal database fault" not in response.text
        unchanged = (await admin_client.get(f"/api/assets/{resource_id}")).json()
        assert unchanged["name"] == "original.txt"
    finally:
        await admin_client.delete(f"/api/assets/{resource_id}")
