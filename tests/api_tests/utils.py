import json
from collections.abc import Callable
from typing import Any

import httpx2
import pytest
from pydantic import BaseModel, ConfigDict, TypeAdapter, ValidationError

from consortium.api.models.error_models import ErrorModel


class _ErrorResponse(BaseModel):
    # Every API error is this envelope; endpoints differ only by `error.code`.
    model_config = ConfigDict(extra="forbid")

    error: ErrorModel


def _format_request_info(test_response: httpx2.Response) -> str:
    try:
        request = test_response.request
        return f"{request.method} {request.url}"
    except RuntimeError:
        return "<no request available>"


def _format_response_body(test_response: httpx2.Response) -> str:
    try:
        return json.dumps(test_response.json(), indent=2, sort_keys=True)
    except json.JSONDecodeError, ValueError:
        return test_response.text


# The paths of every key in `body` that `declared` lacks. `declared` is the body as its
# model serializes it, so these are fields the response carries but the model does not.
def _undeclared_fields(body: Any, declared: Any, path: str = "$") -> list[str]:
    if isinstance(body, dict) and isinstance(declared, dict):
        return [
            undeclared
            for key, value in body.items()
            for undeclared in (
                [f"{path}.{key}"]
                if key not in declared
                else _undeclared_fields(value, declared[key], f"{path}.{key}")
            )
        ]
    if isinstance(body, list) and isinstance(declared, list):
        return [
            undeclared
            for index, (item, declared_item) in enumerate(
                zip(body, declared, strict=True)
            )
            for undeclared in _undeclared_fields(
                item, declared_item, f"{path}[{index}]"
            )
        ]
    return []


def _validate_body(test_response: httpx2.Response, model: Any, context: str) -> Any:
    adapter = TypeAdapter(model)
    try:
        parsed = adapter.validate_json(test_response.content)
    except ValidationError as exc:
        pytest.fail(f"Response body does not match {model}: {exc}\n{context}")
    undeclared = _undeclared_fields(
        test_response.json(), adapter.dump_python(parsed, mode="json")
    )
    if undeclared:
        pytest.fail(
            f"Response fields {undeclared} are not declared by {model}.\n{context}"
        )
    return parsed


# Checks a response's status code, its body against a server response model
# (`expected_model`, e.g. `AgentModel` or `list[AgentModel]`) or, for an error, the
# error envelope and its `code`. The model check is a smoke test, not contract
# coverage: routes with a return annotation are already validated and filtered by
# FastAPI against the same model, so it can only fail where a route returns an
# unfiltered dict or object, or returns something other than the model it documents.
# There, a body field the model does not declare fails the check.
def validate_response(
    test_response: httpx2.Response,
    expected_model: Any = None,
    expected_status_code: int | None = None,
    validator_function: Callable | None = None,
    expected_error_code: str | None = None,
) -> httpx2.Response:
    request_info = _format_request_info(test_response)
    formatted_body = _format_response_body(test_response)
    context = f"Request: {request_info}\nResponse data:\n{formatted_body}"

    if expected_status_code is not None:
        if test_response.status_code != expected_status_code:
            raise AssertionError(
                f"Failed to assert response status code. Expected status code "
                f"'{expected_status_code}' but got status code {test_response.status_code}.\n"
                f"{context}"
            )

    if expected_model is not None:
        _validate_body(test_response, expected_model, context)

    if expected_error_code is not None:
        error = _validate_body(test_response, _ErrorResponse, context).error
        assert error.code == expected_error_code, (
            f"Expected error code '{expected_error_code}' but got '{error.code}'.\n"
            f"{context}"
        )

    if validator_function is not None:
        assert validator_function(test_response), (
            f"Failed to assert response with custom validator function.\n{context}"
        )

    return test_response


# The bodies of the two endpoints that create from a template, whose ID is given under the
# kind's own key (`listener_template_id` or `agent_template_id`). A created object's `name` and
# `description` are display metadata and are therefore fields of their own, separate from
# `options` which carries the creating template's option values. A template is free to
# declare its own option called `name` or `description`: those belong in `options` and are
# never conflated with the fields here. Omitting `name` leaves the server to generate one.
def build_create_request_body(
    template_id_key: str,
    template_id: str,
    options: dict,
    name: str | None = None,
    description: str = "",
) -> dict:
    return {
        template_id_key: template_id,
        "options": options,
        "name": name,
        "description": description,
    }


async def create_listener_from_template(
    admin_client: httpx2.AsyncClient,
    listener_template_id: str,
    option_overrides: dict | None = None,
    name: str | None = None,
    description: str = "",
) -> httpx2.Response:
    template = (
        await admin_client.get(f"/api/listener-templates/{listener_template_id}")
    ).json()
    options = {
        option_name: option["default_value"]
        for option_name, option in template["options"].items()
    }
    options.update(option_overrides or {})
    return await admin_client.post(
        "/api/listeners",
        json=build_create_request_body(
            template_id_key="listener_template_id",
            template_id=listener_template_id,
            options=options,
            name=name,
            description=description,
        ),
    )


async def create_agent_generator_from_template(
    admin_client: httpx2.AsyncClient,
    agent_template_id: str,
    option_overrides: dict | None = None,
    name: str | None = None,
    description: str = "",
) -> httpx2.Response:
    template = (
        await admin_client.get(f"/api/agent-templates/{agent_template_id}")
    ).json()
    options = {
        option_name: option["default_value"]
        for option_name, option in template["options"].items()
    }
    options.update(option_overrides or {})
    return await admin_client.post(
        "/api/agent-generators",
        json=build_create_request_body(
            template_id_key="agent_template_id",
            template_id=agent_template_id,
            options=options,
            name=name,
            description=description,
        ),
    )
