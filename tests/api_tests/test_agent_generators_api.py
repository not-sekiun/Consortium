import uuid

import pytest

from consortium.api.models.agent_generator_models import AgentGeneratorModel
from consortium.framework.signal_exceptions import OptionValueValidationError
from tests.api_tests.utils import (
    create_agent_generator_from_template,
    validate_response,
)

pytestmark = pytest.mark.anyio

# Every lifecycle and permission rule is checked on one generator made from the mock_1
# agent template. Generators made from either mock template go through the same routes.


@pytest.fixture
async def generator(admin_client, load_mock_agent_profiles):
    templates = (await admin_client.get("/api/agent-templates")).json()
    template_id = next(
        template["agent_template_id"]
        for template in templates
        if template["label"] == "consortium.agents.mock_1"
    )
    response = await create_agent_generator_from_template(
        admin_client=admin_client,
        agent_template_id=template_id,
        option_overrides={"name": "original-option-value"},
        name="name-set-at-creation",
        description="description set at creation",
    )
    assert response.status_code == 201, response.text
    created = response.json()
    yield created

    # A test may leave it running or delete it; both teardown calls tolerate that.
    generator_id = created["agent_generator_id"]
    await admin_client.post(f"/api/agent-generators/{generator_id}/stop")
    await admin_client.delete(f"/api/agent-generators/{generator_id}")


async def _start(admin_client, generator_id: str) -> None:
    response = await admin_client.post(f"/api/agent-generators/{generator_id}/start")
    assert response.status_code == 202, response.text


async def test_every_role_can_read_agent_generators(client, generator):
    generator_id = generator["agent_generator_id"]

    validate_response(
        test_response=await client.get("/api/agent-generators"),
        expected_model=list[AgentGeneratorModel],
        expected_status_code=200,
        validator_function=lambda r: (
            generator_id in {x["agent_generator_id"] for x in r.json()}
        ),
    )
    validate_response(
        test_response=await client.get(f"/api/agent-generators/{generator_id}"),
        expected_model=AgentGeneratorModel,
        expected_status_code=200,
    )


@pytest.mark.parametrize("action", ["start", "stop", "cancel"])
async def test_lifecycle_actions_need_admin_or_operator(
    admin_client, spectator_client, client, generator, action
):
    generator_id = generator["agent_generator_id"]
    if action != "start":
        await _start(admin_client, generator_id)

    response = await client.post(f"/api/agent-generators/{generator_id}/{action}")

    if client is spectator_client:
        validate_response(
            test_response=response,
            expected_error_code="FORBIDDEN_ERROR",
            expected_status_code=403,
        )
    else:
        # Lifecycle actions are accepted with no body.
        validate_response(test_response=response, expected_status_code=202)


@pytest.mark.parametrize(
    ("running", "method", "suffix", "body", "error_code"),
    [
        (True, "POST", "/start", None, "AGENT_GENERATOR_ALREADY_RUNNING_ERROR"),
        (False, "POST", "/stop", None, "AGENT_GENERATOR_NOT_RUNNING_ERROR"),
        (False, "POST", "/cancel", None, "AGENT_GENERATOR_NOT_RUNNING_ERROR"),
        (True, "DELETE", "", None, "AGENT_GENERATOR_ALREADY_RUNNING_ERROR"),
        (
            True,
            "PATCH",
            "",
            {"parameters": {}},
            "AGENT_GENERATOR_ALREADY_RUNNING_ERROR",
        ),
    ],
)
async def test_lifecycle_conflicts_return_409(
    admin_client, generator, running, method, suffix, body, error_code
):
    generator_id = generator["agent_generator_id"]
    if running:
        await _start(admin_client, generator_id)

    validate_response(
        test_response=await admin_client.request(
            method, f"/api/agent-generators/{generator_id}{suffix}", json=body
        ),
        expected_error_code=error_code,
        expected_status_code=409,
    )


async def test_update_name_and_description_needs_admin_or_operator(
    spectator_client, client, generator
):
    generator_id = generator["agent_generator_id"]
    update = {"name": uuid.uuid4().hex, "description": uuid.uuid4().hex}

    response = await client.patch(f"/api/agent-generators/{generator_id}", json=update)

    if client is spectator_client:
        validate_response(
            test_response=response,
            expected_error_code="FORBIDDEN_ERROR",
            expected_status_code=403,
        )
        return
    validate_response(
        test_response=response,
        expected_model=AgentGeneratorModel,
        expected_status_code=200,
        validator_function=lambda r: (
            r.json()["name"] == update["name"]
            and r.json()["description"] == update["description"]
        ),
    )


async def test_running_agent_generator_can_still_be_renamed_and_described(
    admin_client, generator
):
    generator_id = generator["agent_generator_id"]
    await _start(admin_client, generator_id)

    for update in ({"name": "new-name"}, {"description": "new-description"}):
        validate_response(
            test_response=await admin_client.patch(
                f"/api/agent-generators/{generator_id}", json=update
            ),
            expected_model=AgentGeneratorModel,
            expected_status_code=200,
        )


@pytest.mark.parametrize(
    ("parameters", "error_code"),
    [
        (
            {"nonexistent_parameter": "value"},
            "INVALID_AGENT_GENERATOR_PARAMETER_NAME_ERROR",
        ),
        (
            {"retry_count": "not_an_int"},
            "INVALID_AGENT_GENERATOR_PARAMETER_VALUE_ERROR",
        ),
    ],
)
async def test_update_rejects_invalid_parameters(
    admin_client, generator, parameters, error_code
):
    validate_response(
        test_response=await admin_client.patch(
            f"/api/agent-generators/{generator['agent_generator_id']}",
            json={"parameters": parameters},
        ),
        expected_error_code=error_code,
        expected_status_code=422,
    )


async def test_parameter_updates_change_only_parameters(admin_client, generator):
    """A generator's name and description are display metadata set explicitly; they are
    never derived from or synced with its parameters. A parameter update leaves them and
    every other parameter alone, even an explicit rename made after creation and a
    parameter that happens to be called "name"."""
    generator_id = generator["agent_generator_id"]
    original = generator["parameters"]

    renamed = await admin_client.patch(
        f"/api/agent-generators/{generator_id}",
        json={"name": "renamed-after-creation"},
    )
    assert renamed.status_code == 200, renamed.text
    response = await admin_client.patch(
        f"/api/agent-generators/{generator_id}",
        json={"parameters": {"retry_count": 9, "name": "updated-option-value"}},
    )
    assert response.status_code == 200, response.text
    updated = response.json()

    assert updated["name"] == "renamed-after-creation"
    assert updated["description"] == "description set at creation"
    assert updated["parameters"] == original | {
        "retry_count": 9,
        "name": "updated-option-value",
    }
    assert (
        await admin_client.get(f"/api/agent-generators/{generator_id}")
    ).json() == updated


async def test_delete_needs_admin_or_operator(
    admin_client, spectator_client, client, generator
):
    generator_id = generator["agent_generator_id"]

    response = await client.delete(f"/api/agent-generators/{generator_id}")

    if client is spectator_client:
        validate_response(
            test_response=response,
            expected_error_code="FORBIDDEN_ERROR",
            expected_status_code=403,
        )
    else:
        validate_response(test_response=response, expected_status_code=204)
        validate_response(
            test_response=await admin_client.get(
                f"/api/agent-generators/{generator_id}"
            ),
            expected_error_code="AGENT_GENERATOR_NOT_FOUND_ERROR",
            expected_status_code=404,
        )


async def test_update_reports_the_detail_of_an_options_validating_function(
    admin_client, services, generator, monkeypatch
):
    def _reject(value):
        raise OptionValueValidationError("Taken.", detail={"allowed": ["free"]})

    generator_id = generator["agent_generator_id"]
    template = (
        services.agent_generators_service.get_agent_generator_by_agent_generator_id(
            generator_id
        ).creating_agent_template
    )
    monkeypatch.setattr(template.options["name"], "validating_function", _reject)

    response = validate_response(
        test_response=await admin_client.patch(
            f"/api/agent-generators/{generator_id}",
            json={"parameters": {"name": "other"}},
        ),
        expected_error_code="INVALID_AGENT_GENERATOR_PARAMETER_VALUE_ERROR",
        expected_status_code=422,
    )
    assert response.json()["error"]["detail"] == {"allowed": ["free"]}


async def test_update_reports_why_the_template_rejects_the_parameters(
    admin_client, services, generator, monkeypatch
):
    def _reject(parameters):
        raise OptionValueValidationError("these do not go together")

    generator_id = generator["agent_generator_id"]
    template = (
        services.agent_generators_service.get_agent_generator_by_agent_generator_id(
            generator_id
        ).creating_agent_template
    )
    monkeypatch.setattr(template, "validating_function", _reject)

    validate_response(
        test_response=await admin_client.patch(
            f"/api/agent-generators/{generator_id}",
            json={"parameters": {"name": "other"}},
        ),
        expected_error_code="AGENT_TEMPLATE_VALIDATING_FUNCTION_ERROR",
        expected_status_code=422,
        validator_function=lambda r: "these do not go together" in r.text,
    )


# An optional option without a concrete default may be unset, which must not get in the
# way of a later update; one with a concrete default rejects explicit None.
async def test_an_optional_parameter_can_be_unset(admin_client, generator):
    url = f"/api/agent-generators/{generator['agent_generator_id']}"

    for parameters in (
        {"extra_headers": {"X-Test": "1"}},
        {"extra_headers": None},
        {"debug": True},
    ):
        response = await admin_client.patch(url, json={"parameters": parameters})
        assert response.status_code == 200, response.text

    assert response.json()["parameters"]["extra_headers"] is None
    assert response.json()["parameters"]["debug"] is True

    rejected = await admin_client.patch(url, json={"parameters": {"sleep_time": None}})
    assert rejected.status_code == 422, rejected.text


# Python's JSON parser reads the first, and 1e999 is valid JSON that it reads as infinity.
@pytest.mark.parametrize("number", ["NaN", "1e999"])
async def test_numbers_that_json_cannot_represent_are_rejected(
    admin_client, generator, number
):
    generator_url = f"/api/agent-generators/{generator['agent_generator_id']}"
    template_id = generator["creating_agent_template"]["agent_template_id"]
    for method, url, body in (
        ("PATCH", generator_url, f'{{"parameters": {{"sleep_time": {number}}}}}'),
        ("PATCH", generator_url, f'{{"parameters": {{"retry_count": {number}}}}}'),
        (
            "POST",
            "/api/agent-generators",
            f'{{"agent_template_id": "{template_id}", '
            f'"options": {{"sleep_time": {number}}}}}',
        ),
    ):
        response = await admin_client.request(
            method, url, content=body, headers={"Content-Type": "application/json"}
        )
        assert response.status_code == 422, response.text
