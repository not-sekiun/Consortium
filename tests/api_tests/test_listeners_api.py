import uuid

import pytest

from consortium.api.models.listener_models import ListenerModel
from consortium.framework.options import SingleValueOption
from consortium.framework.signal_exceptions import OptionValueValidationError
from consortium.server.objects.remote_provider_objects import RemoteProvider
from consortium.server.remote.remote_listener_template import (
    RemoteListenerTemplateRegistration,
)
from tests.api_tests.utils import create_listener_from_template, validate_response

pytestmark = pytest.mark.anyio

# Every lifecycle and permission rule is checked on one listener made from the mock_1
# template. Listeners made from either mock template go through the same routes, and
# mock_1 is the template whose endpoint is derived from a parameter.


@pytest.fixture
async def listener(admin_client, load_mock_listener_profiles):
    templates = (await admin_client.get("/api/listener-templates")).json()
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
        test_response=await client.get("/api/listeners"),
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


async def test_update_handles_remote_listener_after_template_options_change(
    admin_client, services
):
    providers = services.remote_providers_service
    remote_provider = RemoteProvider(
        provider_name="listener-box",
        protocol_version="1.0",
        remote_address="ipv4:127.0.0.1:53125",
    )
    providers.add_remote_provider(remote_provider=remote_provider)
    listener_id = None
    try:
        v1 = providers.add_remote_listener_template(
            remote_provider=remote_provider,
            registration=RemoteListenerTemplateRegistration(
                label="tests.listeners.schema_change",
                name="Remote DNS",
                description="",
                version="1.0.0",
                compatible_framework_version=">=0.1.0a1",
                authors=["tests"],
                listener_type="dns",
                options=[
                    SingleValueOption(name="domain", value_type=str, required=True),
                    SingleValueOption(
                        name="ttl", value_type=int, default_value=60, required=False
                    ),
                ],
            ),
        )
        created = (
            await admin_client.post(
                "/api/listeners",
                json={
                    "listener_template_id": str(v1.listener_template_id),
                    "name": "remote-dns",
                    "options": {"domain": "example.com"},
                },
            )
        ).json()
        listener_id = created["listener_id"]

        # Template drops `ttl` and adds required `port`, and the listener adopts it.
        providers.remove_remote_listener_template(
            remote_provider=remote_provider, label="tests.listeners.schema_change"
        )
        v2 = providers.add_remote_listener_template(
            remote_provider=remote_provider,
            registration=RemoteListenerTemplateRegistration(
                label="tests.listeners.schema_change",
                name="Remote DNS",
                description="",
                version="2.0.0",
                compatible_framework_version=">=0.1.0a1",
                authors=["tests"],
                listener_type="dns",
                options=[
                    SingleValueOption(name="domain", value_type=str, required=True),
                    SingleValueOption(name="port", value_type=int, required=True),
                ],
            ),
        )
        listener_obj = services.listeners_service.get_listener_by_listener_id(
            listener_id
        )
        listener_obj.creating_listener_template = v2

        validate_response(
            test_response=await admin_client.patch(
                f"/api/listeners/{listener_id}",
                json={"parameters": {"domain": "new.example.com"}},
            ),
            expected_error_code="MISSING_REQUIRED_LISTENER_TEMPLATE_OPTION_ERROR",
            expected_status_code=422,
        )

        updated = validate_response(
            test_response=await admin_client.patch(
                f"/api/listeners/{listener_id}",
                json={"parameters": {"port": 443}},
            ),
            expected_model=ListenerModel,
            expected_status_code=200,
        ).json()
        assert updated["parameters"] == {"domain": "example.com", "port": 443}
    finally:
        if listener_id is not None:
            await admin_client.delete(f"/api/listeners/{listener_id}")
        if remote_provider in providers.get_all_remote_providers():
            providers.remove_remote_provider(remote_provider=remote_provider)
