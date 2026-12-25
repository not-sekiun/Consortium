import uuid

import pytest

from consortium.api.models.listener_models import ListenerModel
from consortium.framework.signal_exceptions import OptionValueValidationError
from tests.api_tests.utils import create_listener_from_template, validate_response

pytestmark = pytest.mark.anyio

# Every lifecycle and permission rule is checked on one listener made from the mock_1
# template. Listeners made from either mock template go through the same routes, and
# mock_1 is the template whose endpoint is derived from a parameter.


@pytest.fixture
async def listener(admin_client, load_mock_listener_profiles):
    templates = (await admin_client.get("/api/listener-templates/all")).json()
    template_id = next(
        template["listener_template_id"]
        for template in templates
        if template["label"] == "consortium.listeners.mock_1"
    )
    response = await create_listener_from_template(
        admin_client=admin_client,
        listener_template_id=template_id,
        option_overrides={"name": "original-option-value"},
        name="name-set-at-creation",
        description="description set at creation",
    )
    assert response.status_code == 201, response.text
    created = response.json()
    yield created

    # A test may leave it running or delete it; both teardown calls tolerate that.
    listener_id = created["listener_id"]
    await admin_client.post(f"/api/listeners/{listener_id}/stop")
    await admin_client.delete(f"/api/listeners/{listener_id}")


async def _start(admin_client, listener_id: str) -> None:
    response = await admin_client.post(f"/api/listeners/{listener_id}/start")
    assert response.status_code == 202, response.text


async def test_every_role_can_read_listeners(client, listener):
    listener_id = listener["listener_id"]

    validate_response(
        test_response=await client.get("/api/listeners/all"),
        expected_model=list[ListenerModel],
        expected_status_code=200,
        validator_function=lambda r: (
            listener_id in {x["listener_id"] for x in r.json()}
        ),
    )
    validate_response(
        test_response=await client.get(f"/api/listeners/{listener_id}"),
        expected_model=ListenerModel,
        expected_status_code=200,
    )


@pytest.mark.parametrize("action", ["start", "stop", "cancel"])
async def test_lifecycle_actions_need_admin_or_operator(
    admin_client, spectator_client, client, listener, action
):
    listener_id = listener["listener_id"]
    if action != "start":
        await _start(admin_client, listener_id)

    response = await client.post(f"/api/listeners/{listener_id}/{action}")

    if client is spectator_client:
        validate_response(
            test_response=response,
            expected_error_code="FORBIDDEN_ERROR",
            expected_status_code=403,
        )
    else:
        validate_response(
            test_response=response,
            expected_model=ListenerModel,
            expected_status_code=202,
        )


@pytest.mark.parametrize(
    ("running", "method", "suffix", "body", "error_code"),
    [
        (True, "POST", "/start", None, "LISTENER_ALREADY_RUNNING_ERROR"),
        (False, "POST", "/stop", None, "LISTENER_NOT_RUNNING_ERROR"),
        (False, "POST", "/cancel", None, "LISTENER_NOT_RUNNING_ERROR"),
        (True, "DELETE", "", None, "LISTENER_ALREADY_RUNNING_ERROR"),
        (True, "PATCH", "", {"parameters": {}}, "LISTENER_ALREADY_RUNNING_ERROR"),
    ],
)
async def test_lifecycle_conflicts_return_409(
    admin_client, listener, running, method, suffix, body, error_code
):
    listener_id = listener["listener_id"]
    if running:
        await _start(admin_client, listener_id)

    validate_response(
        test_response=await admin_client.request(
            method, f"/api/listeners/{listener_id}{suffix}", json=body
        ),
        expected_error_code=error_code,
        expected_status_code=409,
    )


async def test_update_name_and_description_needs_admin_or_operator(
    spectator_client, client, listener
):
    listener_id = listener["listener_id"]
    update = {"name": uuid.uuid4().hex, "description": uuid.uuid4().hex}

    response = await client.patch(f"/api/listeners/{listener_id}", json=update)

    if client is spectator_client:
        validate_response(
            test_response=response,
            expected_error_code="FORBIDDEN_ERROR",
            expected_status_code=403,
        )
        return
    validate_response(
        test_response=response, expected_model=ListenerModel, expected_status_code=200
    )
    validate_response(
        test_response=await client.get(f"/api/listeners/{listener_id}"),
        expected_model=ListenerModel,
        expected_status_code=200,
        validator_function=lambda r: (
            r.json()["name"] == update["name"]
            and r.json()["description"] == update["description"]
        ),
    )


async def test_running_listener_can_still_be_renamed_and_described(
    admin_client, listener
):
    listener_id = listener["listener_id"]
    await _start(admin_client, listener_id)

    for update in ({"name": "new-name"}, {"description": "new-description"}):
        validate_response(
            test_response=await admin_client.patch(
                f"/api/listeners/{listener_id}", json=update
            ),
            expected_model=ListenerModel,
            expected_status_code=200,
        )


@pytest.mark.parametrize(
    ("parameters", "error_code"),
    [
        ({"nonexistent_parameter": "value"}, "INVALID_LISTENER_PARAMETER_NAME_ERROR"),
        ({"timeout": "not_an_int"}, "INVALID_LISTENER_PARAMETER_VALUE_ERROR"),
    ],
)
async def test_update_rejects_invalid_parameters(
    admin_client, listener, parameters, error_code
):
    validate_response(
        test_response=await admin_client.patch(
            f"/api/listeners/{listener['listener_id']}",
            json={"parameters": parameters},
        ),
        expected_error_code=error_code,
        expected_status_code=422,
    )


async def test_parameter_updates_change_only_parameters_and_the_endpoint(
    admin_client, listener
):
    """A listener's name and description are display metadata set explicitly; they are
    never derived from or synced with its parameters. A parameter update leaves them and
    every other parameter alone, even an explicit rename made after creation and a
    parameter that happens to be called "name". Only the endpoint is re-derived."""
    listener_id = listener["listener_id"]
    original = listener["parameters"]

    renamed = await admin_client.patch(
        f"/api/listeners/{listener_id}", json={"name": "renamed-after-creation"}
    )
    assert renamed.status_code == 200, renamed.text
    response = await admin_client.patch(
        f"/api/listeners/{listener_id}",
        json={"parameters": {"timeout": 77, "name": "updated-option-value"}},
    )
    assert response.status_code == 200, response.text
    updated = response.json()

    assert updated["name"] == "renamed-after-creation"
    assert updated["description"] == "description set at creation"
    assert updated["parameters"] == original | {
        "timeout": 77,
        "name": "updated-option-value",
    }
    # mock_1 builds its endpoint from the timeout parameter.
    assert updated["endpoint"] != listener["endpoint"]
    assert "77" in updated["endpoint"]
    assert (await admin_client.get(f"/api/listeners/{listener_id}")).json() == updated


async def test_delete_needs_admin_or_operator(
    admin_client, spectator_client, client, listener
):
    listener_id = listener["listener_id"]

    response = await client.delete(f"/api/listeners/{listener_id}")

    if client is spectator_client:
        validate_response(
            test_response=response,
            expected_error_code="FORBIDDEN_ERROR",
            expected_status_code=403,
        )
    else:
        validate_response(test_response=response, expected_status_code=204)
        validate_response(
            test_response=await admin_client.get(f"/api/listeners/{listener_id}"),
            expected_error_code="LISTENER_NOT_FOUND_ERROR",
            expected_status_code=404,
        )


async def test_update_reports_the_detail_of_an_options_validating_function(
    admin_client, services, listener, monkeypatch
):
    def _reject(value):
        raise OptionValueValidationError("Taken.", detail={"allowed": ["free"]})

    listener_id = listener["listener_id"]
    template = services.listeners_service.get_listener_by_listener_id(
        listener_id
    ).creating_listener_template
    monkeypatch.setattr(template.options["name"], "validating_function", _reject)

    response = validate_response(
        test_response=await admin_client.patch(
            f"/api/listeners/{listener_id}", json={"parameters": {"name": "other"}}
        ),
        expected_error_code="INVALID_LISTENER_PARAMETER_VALUE_ERROR",
        expected_status_code=422,
    )
    assert response.json()["error"]["detail"] == {"allowed": ["free"]}


async def test_update_reports_why_the_template_rejects_the_parameters(
    admin_client, services, listener, monkeypatch
):
    def _reject(parameters):
        raise OptionValueValidationError("these do not go together")

    listener_id = listener["listener_id"]
    template = services.listeners_service.get_listener_by_listener_id(
        listener_id
    ).creating_listener_template
    monkeypatch.setattr(template, "validating_function", _reject)

    validate_response(
        test_response=await admin_client.patch(
            f"/api/listeners/{listener_id}", json={"parameters": {"name": "other"}}
        ),
        expected_error_code="LISTENER_TEMPLATE_VALIDATING_FUNCTION_ERROR",
        expected_status_code=422,
        validator_function=lambda r: "these do not go together" in r.text,
    )
