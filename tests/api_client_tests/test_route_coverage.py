import typing

import pytest

from consortium.api.rest import RestAPI

pytestmark = pytest.mark.anyio

# Every operator API route and the RestAPI method that calls it. The method's return
# annotation must be the model the route declares for its success status.
ROUTE_METHODS: dict[tuple[str, str], str] = {
    ("POST", "/api/users/{user_id}/logout"): "logout_user",
    (
        "POST",
        "/api/user-accounts/{user_account_id}/logout",
    ): "logout_user_account",
    ("POST", "/api/ws/tickets"): "issue_websocket_ticket",
    ("GET", "/api/ws/channels"): "get_all_channels",
    ("GET", "/api/ws/channels/{channel_id}"): "get_channel",
    ("GET", "/api/server/release"): "get_server_release",
    ("GET", "/api/server/config"): "get_server_config",
    ("GET", "/api/listener-templates"): "get_all_listener_templates",
    (
        "GET",
        "/api/listener-templates/{listener_template_id}",
    ): "get_listener_template",
    (
        "POST",
        "/api/listeners",
    ): "create_listener",
    ("GET", "/api/listeners"): "get_all_listeners",
    ("GET", "/api/listeners/{listener_id}"): "get_listener",
    ("PATCH", "/api/listeners/{listener_id}"): "update_listener",
    ("DELETE", "/api/listeners/{listener_id}"): "delete_listener",
    ("POST", "/api/listeners/{listener_id}/start"): "start_listener",
    ("POST", "/api/listeners/{listener_id}/stop"): "stop_listener",
    ("POST", "/api/listeners/{listener_id}/cancel"): "cancel_listener",
    ("GET", "/api/agent-templates"): "get_all_agent_templates",
    (
        "GET",
        "/api/agent-templates/{agent_template_id}",
    ): "get_agent_template",
    (
        "POST",
        "/api/agent-generators",
    ): "create_agent_generator",
    ("GET", "/api/agent-generators"): "get_all_agent_generators",
    (
        "GET",
        "/api/agent-generators/{agent_generator_id}",
    ): "get_agent_generator",
    (
        "PATCH",
        "/api/agent-generators/{agent_generator_id}",
    ): "update_agent_generator",
    (
        "DELETE",
        "/api/agent-generators/{agent_generator_id}",
    ): "delete_agent_generator",
    (
        "POST",
        "/api/agent-generators/{agent_generator_id}/start",
    ): "start_agent_generator",
    (
        "POST",
        "/api/agent-generators/{agent_generator_id}/stop",
    ): "stop_agent_generator",
    (
        "POST",
        "/api/agent-generators/{agent_generator_id}/cancel",
    ): "cancel_agent_generator",
    ("GET", "/api/remote-providers"): "get_all_remote_providers",
    (
        "GET",
        "/api/remote-providers/{provider_id}",
    ): "get_remote_provider",
    ("GET", "/api/agents"): "get_all_agents",
    ("GET", "/api/agents/{agent_id}"): "get_agent",
    ("PATCH", "/api/agents/{agent_id}"): "update_agent",
    ("DELETE", "/api/agents/{agent_id}"): "delete_agent",
    ("POST", "/api/agents/{agent_id}/tasks"): "task_agent",
    ("GET", "/api/tasks"): "get_all_tasks",
    ("GET", "/api/tasks/{task_id}"): "get_task",
    ("POST", "/api/tasks/{task_id}/cancel"): "cancel_task",
    ("DELETE", "/api/tasks/{task_id}"): "delete_task",
    ("GET", "/api/credentials"): "get_all_credentials",
    ("POST", "/api/credentials"): "ingest_credential",
    ("POST", "/api/credentials/batch"): "ingest_credentials",
    ("GET", "/api/credentials/{credential_id}"): "get_credential",
    (
        "GET",
        "/api/credentials/{credential_id}/secret",
    ): "get_credential_secret",
    (
        "GET",
        "/api/credentials/{credential_id}/sightings",
    ): "get_credential_sightings",
    ("PATCH", "/api/credentials/{credential_id}"): "update_credential",
    ("DELETE", "/api/credentials/{credential_id}"): "delete_credential",
    ("GET", "/api/users/me"): "get_own_user",
    ("GET", "/api/users"): "get_all_users",
    ("GET", "/api/users/{user_id}"): "get_user",
    ("PATCH", "/api/users/me"): "update_own_user",
    ("PATCH", "/api/users/{user_id}"): "update_user",
    ("GET", "/api/user-accounts"): "get_all_user_accounts",
    ("GET", "/api/user-accounts/me"): "get_own_user_account",
    (
        "GET",
        "/api/user-accounts/{user_account_id}",
    ): "get_user_account",
    ("POST", "/api/user-accounts"): "create_user_account",
    ("PATCH", "/api/user-accounts/me"): "update_own_user_account",
    (
        "PATCH",
        "/api/user-accounts/{user_account_id}",
    ): "update_user_account",
    (
        "DELETE",
        "/api/user-accounts/{user_account_id}",
    ): "delete_user_account",
    ("GET", "/api/roles"): "get_all_roles",
    ("POST", "/api/roles"): "create_role",
    ("GET", "/api/roles/{role_id}"): "get_role",
    ("PATCH", "/api/roles/{role_id}"): "update_role",
    ("DELETE", "/api/roles/{role_id}"): "delete_role",
    ("GET", "/api/assets"): "get_all_assets",
    ("GET", "/api/assets/{resource_id}"): "get_asset",
    ("PATCH", "/api/assets/{resource_id}"): "update_asset",
    ("DELETE", "/api/assets/{resource_id}"): "delete_asset",
    ("POST", "/api/assets"): "upload_asset",
    ("GET", "/api/artifacts"): "get_all_artifacts",
    ("GET", "/api/artifacts/{resource_id}"): "get_artifact",
    ("PATCH", "/api/artifacts/{resource_id}"): "update_artifact",
    ("DELETE", "/api/artifacts/{resource_id}"): "delete_artifact",
    ("GET", "/api/payloads"): "get_all_payloads",
    ("GET", "/api/payloads/{resource_id}"): "get_payload",
    ("PATCH", "/api/payloads/{resource_id}"): "update_payload",
    ("DELETE", "/api/payloads/{resource_id}"): "delete_payload",
    ("POST", "/api/stages"): "create_stage",
    ("GET", "/api/stages"): "get_all_stages",
    ("GET", "/api/stages/{stage_id}"): "get_stage",
    ("PATCH", "/api/stages/{stage_id}"): "update_stage",
    ("DELETE", "/api/stages/{stage_id}"): "delete_stage",
}

# Routes whose RestAPI method returns something other than a declared model.
UNTYPED_ROUTE_METHODS: dict[tuple[str, str], str] = {
    # The login exchange happens inside `connect`.
    ("POST", "/api/login"): "connect",
    # Logging out happens inside `disconnect`.
    ("POST", "/api/logout"): "disconnect",
    # File downloads stream bytes.
    ("GET", "/api/assets/{resource_id}/download"): "download_asset",
    (
        "GET",
        "/api/artifacts/{resource_id}/download",
    ): "download_artifact",
    (
        "GET",
        "/api/payloads/{resource_id}/download",
    ): "download_payload",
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
