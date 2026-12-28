import typing

import pytest

from consortium.api.rest import RestAPI

pytestmark = pytest.mark.anyio

# Every operator API route and the RestAPI method that calls it. The method's return
# annotation must be the model the route declares for its success status.
ROUTE_METHODS: dict[tuple[str, str], str] = {
    ("POST", "/api/logout/user/{user_id}"): "logout_user_by_user_id",
    (
        "POST",
        "/api/logout/user-account/{user_account_id}",
    ): "logout_user_account_by_user_account_id",
    ("POST", "/api/ws/ticket"): "issue_websocket_ticket",
    ("GET", "/api/ws/channels"): "get_all_channels",
    ("GET", "/api/ws/channels/{channel_id}"): "get_channel_by_channel_id",
    ("GET", "/api/server/release"): "get_server_release",
    ("GET", "/api/server/config"): "get_server_config",
    ("GET", "/api/listener-templates/all"): "get_all_listener_templates",
    (
        "GET",
        "/api/listener-templates/{listener_template_id}",
    ): "get_listener_template_by_listener_template_id",
    (
        "POST",
        "/api/listener-templates/{listener_template_id}",
    ): "create_listener_through_listener_template_by_listener_template_id",
    ("GET", "/api/listeners/all"): "get_all_listeners",
    ("GET", "/api/listeners/{listener_id}"): "get_listener_by_listener_id",
    ("PATCH", "/api/listeners/{listener_id}"): "update_listener_by_listener_id",
    ("DELETE", "/api/listeners/{listener_id}"): "delete_listener_by_listener_id",
    ("POST", "/api/listeners/{listener_id}/start"): "start_listener_by_listener_id",
    ("POST", "/api/listeners/{listener_id}/stop"): "stop_listener_by_listener_id",
    ("POST", "/api/listeners/{listener_id}/cancel"): "cancel_listener_by_listener_id",
    ("GET", "/api/agent-templates/all"): "get_all_agent_templates",
    (
        "GET",
        "/api/agent-templates/{agent_template_id}",
    ): "get_agent_template_by_agent_template_id",
    (
        "POST",
        "/api/agent-templates/{agent_template_id}",
    ): "create_agent_generator_through_agent_template_by_agent_template_id",
    ("GET", "/api/agent-generators/all"): "get_all_agent_generators",
    (
        "GET",
        "/api/agent-generators/{agent_generator_id}",
    ): "get_agent_generator_by_agent_generator_id",
    (
        "PATCH",
        "/api/agent-generators/{agent_generator_id}",
    ): "update_agent_generator_by_agent_generator_id",
    (
        "DELETE",
        "/api/agent-generators/{agent_generator_id}",
    ): "delete_agent_generator_by_agent_generator_id",
    (
        "POST",
        "/api/agent-generators/{agent_generator_id}/start",
    ): "start_agent_generator_by_agent_generator_id",
    (
        "POST",
        "/api/agent-generators/{agent_generator_id}/stop",
    ): "stop_agent_generator_by_agent_generator_id",
    (
        "POST",
        "/api/agent-generators/{agent_generator_id}/cancel",
    ): "cancel_agent_generator_by_agent_generator_id",
    ("GET", "/api/remote-providers/all"): "get_all_remote_providers",
    (
        "GET",
        "/api/remote-providers/{provider_id}",
    ): "get_remote_provider_by_provider_id",
    ("GET", "/api/agents/all"): "get_all_agents",
    ("GET", "/api/agents/{agent_id}"): "get_agent_by_agent_id",
    ("PATCH", "/api/agents/{agent_id}"): "update_agent_by_agent_id",
    ("DELETE", "/api/agents/{agent_id}"): "delete_agent_by_agent_id",
    ("POST", "/api/agents/{agent_id}/tasks"): "task_agent_by_agent_id",
    ("GET", "/api/tasks/all"): "get_all_agent_tasks",
    ("GET", "/api/tasks/{task_id}"): "get_agent_task_by_task_id",
    ("POST", "/api/tasks/{task_id}/cancel"): "cancel_task_by_task_id",
    ("DELETE", "/api/tasks/{task_id}"): "delete_task_by_task_id",
    ("GET", "/api/users/me"): "get_own_user_info",
    ("GET", "/api/users/all"): "get_all_users_info",
    ("GET", "/api/users/{user_id}"): "get_user_info_by_user_id",
    ("PATCH", "/api/users/me"): "update_own_user_display_name",
    ("PATCH", "/api/users/{user_id}"): "update_user_display_name_by_user_id",
    ("GET", "/api/user-accounts/all"): "get_all_user_accounts",
    ("GET", "/api/user-accounts/me"): "get_own_user_account",
    (
        "GET",
        "/api/user-accounts/{user_account_id}",
    ): "get_user_account_by_user_account_id",
    ("POST", "/api/user-accounts"): "create_user_account",
    ("PATCH", "/api/user-accounts/me"): "update_own_user_account",
    (
        "PATCH",
        "/api/user-accounts/{user_account_id}",
    ): "update_user_account_by_user_account_id",
    (
        "DELETE",
        "/api/user-accounts/{user_account_id}",
    ): "delete_user_account_by_user_account_id",
    ("GET", "/api/roles/all"): "get_all_roles",
    ("POST", "/api/roles"): "create_role",
    ("GET", "/api/roles/{role_id}"): "get_role_by_role_id",
    ("PATCH", "/api/roles/{role_id}"): "update_role_by_role_id",
    ("DELETE", "/api/roles/{role_id}"): "delete_role_by_role_id",
    ("GET", "/api/assets/all"): "get_all_assets",
    ("GET", "/api/assets/{resource_id}"): "get_asset_by_resource_id",
    ("PATCH", "/api/assets/{resource_id}"): "update_asset_by_resource_id",
    ("DELETE", "/api/assets/{resource_id}"): "delete_asset_by_resource_id",
    ("POST", "/api/assets/upload"): "upload_asset",
    ("GET", "/api/artifacts/all"): "get_all_artifacts",
    ("GET", "/api/artifacts/{resource_id}"): "get_artifact_by_resource_id",
    ("PATCH", "/api/artifacts/{resource_id}"): "update_artifact_by_resource_id",
    ("DELETE", "/api/artifacts/{resource_id}"): "delete_artifact_by_resource_id",
    ("GET", "/api/payloads/all"): "get_all_payloads",
    ("GET", "/api/payloads/{resource_id}"): "get_payload_by_resource_id",
    ("PATCH", "/api/payloads/{resource_id}"): "update_payload_by_resource_id",
    ("DELETE", "/api/payloads/{resource_id}"): "delete_payload_by_resource_id",
}

# Routes whose RestAPI method returns something other than a declared model.
UNTYPED_ROUTE_METHODS: dict[tuple[str, str], str] = {
    # The login exchange happens inside `connect`.
    ("POST", "/api/login"): "connect",
    # Logging out happens inside `disconnect`.
    ("POST", "/api/logout"): "disconnect",
    # File downloads stream bytes.
    ("GET", "/api/assets/download/{resource_id}"): "download_asset_by_resource_id",
    (
        "GET",
        "/api/artifacts/download/{resource_id}",
    ): "download_artifact_by_resource_id",
    (
        "GET",
        "/api/payloads/download/{resource_id}",
    ): "download_payload_by_resource_id",
}

_HTTP_METHODS = {"get", "post", "put", "patch", "delete"}


# The operator API as published in the OpenAPI schema: (METHOD, path) -> operation.
def _api_operations(app) -> dict[tuple[str, str], dict]:
    return {
        (method.upper(), path): operation
        for path, path_item in app.openapi()["paths"].items()
        if path.startswith("/api/")
        for method, operation in path_item.items()
        if method in _HTTP_METHODS
    }


# A success response's body schema, reduced to (container, model name): a model is
# `(None, "Name")`, a list of models `("array", "Name")`, and no body `None`.
def _declared_body(operation: dict) -> tuple[str | None, str] | None:
    for status in ("200", "201", "202", "204"):
        if status in operation["responses"]:
            content = operation["responses"][status].get("content")
            break
    else:
        return None
    if not content:
        return None
    schema = content["application/json"]["schema"]
    if schema.get("type") == "array":
        return ("array", schema["items"]["$ref"].rsplit("/", 1)[-1])
    if "$ref" in schema:
        return (None, schema["$ref"].rsplit("/", 1)[-1])
    return None


def _returned_body(annotation) -> tuple[str | None, str] | None:
    if annotation is type(None):
        return None
    if typing.get_origin(annotation) is list:
        return ("array", typing.get_args(annotation)[0].__name__)
    return (None, annotation.__name__)


async def test_every_operator_route_has_a_rest_api_method(app):
    operations = _api_operations(app)
    covered = ROUTE_METHODS.keys() | UNTYPED_ROUTE_METHODS.keys()
    assert sorted(operations.keys() - covered) == []
    assert sorted(covered - operations.keys()) == []
    for method_name in (*ROUTE_METHODS.values(), *UNTYPED_ROUTE_METHODS.values()):
        assert callable(getattr(RestAPI, method_name, None)), method_name


async def test_rest_api_methods_return_the_declared_models(app):
    operations = _api_operations(app)
    mismatches = []
    for key, method_name in ROUTE_METHODS.items():
        declared = _declared_body(operations[key])
        returned = _returned_body(
            typing.get_type_hints(getattr(RestAPI, method_name))["return"]
        )
        if declared != returned:
            mismatches.append(f"{key} {method_name}: {returned} != {declared}")
    assert mismatches == []
