import io

import pytest

from tests.api_tests.common_json_response_schemas import FORBIDDEN_ERROR_JSON_SCHEMA
from tests.api_tests.framework_components_json_response_schemas import (
    ALL_ARTIFACTS_JSON_SCHEMA,
    ALL_ASSETS_JSON_SCHEMA,
    ALL_PAYLOADS_JSON_SCHEMA,
    ARTIFACT_JSON_SCHEMA,
    ASSET_JSON_SCHEMA,
    PAYLOAD_JSON_SCHEMA,
    RESOURCE_NOT_FOUND_ERROR_JSON_SCHEMA,
)
from tests.api_tests.utils import validate_response

pytestmark = pytest.mark.anyio

_RESOURCE_SPECS = [
    ("assets", ALL_ASSETS_JSON_SCHEMA, ASSET_JSON_SCHEMA),
    ("artifacts", ALL_ARTIFACTS_JSON_SCHEMA, ARTIFACT_JSON_SCHEMA),
    ("payloads", ALL_PAYLOADS_JSON_SCHEMA, PAYLOAD_JSON_SCHEMA),
]
_MISSING_UUID = "00000000-0000-4000-8000-000000000020"


async def _seed_resource(
    resource_kind: str, admin_client, services, mock_agent_template_ids
) -> tuple[str, dict]:
    if resource_kind == "assets":
        response = await admin_client.post(
            "/api/assets/upload",
            data={"is_directory": "false"},
            files={"file": ("original.txt", io.BytesIO(b"hello world"), "text/plain")},
        )
        assert response.status_code == 200, response.text
        body = response.json()
        return body["resource_id"], body["data"]

    if resource_kind == "artifacts":
        artifact = await services.artifacts_service.create_artifact_file(
            content=b"artifact content",
            name="original.txt",
            description="original description",
        )
        body = artifact.to_json()
        return body["resource_id"], body["data"]

    template_id = mock_agent_template_ids[0]
    template = (await admin_client.get(f"/api/agent-templates/{template_id}")).json()
    build_parameters = {
        name: opt["default_value"]
        for name, opt in template["options"].items()
        if opt["default_value"] is not None
    }
    payload = await services.payloads_service.create_payload_file(
        agent_template_id=template_id,
        build_parameters=build_parameters,
        content=b"payload content",
        name="original.txt",
        description="original description",
    )
    body = payload.to_json()
    return body["resource_id"], body["data"]


@pytest.mark.parametrize(
    ("resource_kind", "all_schema", "_item_schema"), _RESOURCE_SPECS
)
async def test_get_all_repository_resources(
    client, resource_kind, all_schema, _item_schema
):
    validate_response(
        test_response=await client.get(f"/api/{resource_kind}/all"),
        expected_json_schema=all_schema,
        expected_status_code=200,
    )


@pytest.mark.parametrize(
    ("resource_kind", "_all_schema", "_item_schema"), _RESOURCE_SPECS
)
async def test_get_repository_resource_by_unknown_id_returns_404(
    client, resource_kind, _all_schema, _item_schema
):
    validate_response(
        test_response=await client.get(f"/api/{resource_kind}/{_MISSING_UUID}"),
        expected_json_schema=RESOURCE_NOT_FOUND_ERROR_JSON_SCHEMA,
        expected_status_code=404,
    )


@pytest.mark.parametrize(
    ("resource_kind", "_all_schema", "_item_schema"), _RESOURCE_SPECS
)
@pytest.mark.parametrize(
    ("method", "suffix", "json_body"),
    [
        ("DELETE", f"/{_MISSING_UUID}", None),
        ("GET", f"/download/{_MISSING_UUID}", None),
        ("PATCH", f"/{_MISSING_UUID}", {"name": "new-name"}),
    ],
)
async def test_repository_resource_mutation_and_download_rbac(
    admin_client,
    operator_client,
    client,
    resource_kind,
    _all_schema,
    _item_schema,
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
            expected_json_schema=RESOURCE_NOT_FOUND_ERROR_JSON_SCHEMA,
            expected_status_code=404,
        )
    else:
        validate_response(
            test_response=response,
            expected_json_schema=FORBIDDEN_ERROR_JSON_SCHEMA,
            expected_status_code=403,
        )


@pytest.mark.parametrize(
    ("resource_kind", "_all_schema", "item_schema"), _RESOURCE_SPECS
)
async def test_update_repository_resource_updates_name_and_description_and_ignores_data(
    admin_client,
    services,
    mock_agent_template_ids,
    resource_kind,
    _all_schema,
    item_schema,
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
            expected_json_schema=item_schema,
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
            expected_json_schema=item_schema,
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
