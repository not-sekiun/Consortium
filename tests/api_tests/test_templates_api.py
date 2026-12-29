from dataclasses import dataclass

import pytest

from consortium.api.models.agent_generator_models import AgentGeneratorModel
from consortium.api.models.agent_template_models import AgentTemplateModel
from consortium.api.models.listener_models import ListenerModel
from consortium.api.models.listener_template_models import ListenerTemplateModel
from tests.api_tests.utils import build_create_request_body, validate_response

pytestmark = [
    pytest.mark.anyio,
    pytest.mark.usefixtures(
        "delete_listeners_after_test", "delete_agent_generators_after_test"
    ),
]

# Listener templates create listeners and agent templates create agent generators
# through matching routes and the same rules, so each test runs once per kind, on that kind's
# mock_1 template.


@dataclass(frozen=True)
class _Kind:
    path: str
    created_path: str
    template_id_key: str
    template_model: type
    created_model: type
    label: str
    error_prefix: str
    int_option: str


_KINDS = {
    "listener": _Kind(
        path="/api/listener-templates",
        created_path="/api/listeners",
        template_id_key="listener_template_id",
        template_model=ListenerTemplateModel,
        created_model=ListenerModel,
        label="consortium.listeners.mock_1",
        error_prefix="LISTENER_TEMPLATE",
        int_option="timeout",
    ),
    "agent": _Kind(
        path="/api/agent-templates",
        created_path="/api/agent-generators",
        template_id_key="agent_template_id",
        template_model=AgentTemplateModel,
        created_model=AgentGeneratorModel,
        label="consortium.agents.mock_1",
        error_prefix="AGENT_TEMPLATE",
        int_option="retry_count",
    ),
}


# Both mock profile sets are loaded once per session, so every kind can rely on them.
@pytest.fixture(params=list(_KINDS))
def kind(request, load_mock_listener_profiles, load_mock_agent_profiles) -> _Kind:
    return _KINDS[request.param]


@pytest.fixture
async def template(admin_client, kind) -> dict:
    templates = (await admin_client.get(f"{kind.path}")).json()
    return next(t for t in templates if t["label"] == kind.label)


def _defaults(template: dict) -> dict:
    return {name: opt["default_value"] for name, opt in template["options"].items()}


async def _create(
    admin_client, kind, template, options=None, name=None, description=""
):
    return await admin_client.post(
        kind.created_path,
        json=build_create_request_body(
            template_id_key=kind.template_id_key,
            template_id=template[kind.template_id_key],
            options=_defaults(template) | (options or {}),
            name=name,
            description=description,
        ),
    )


async def test_every_role_can_read_templates(client, kind, template):
    validate_response(
        test_response=await client.get(f"{kind.path}"),
        expected_model=list[kind.template_model],
        expected_status_code=200,
    )
    validate_response(
        test_response=await client.get(f"{kind.path}/{template[kind.template_id_key]}"),
        expected_model=kind.template_model,
        expected_status_code=200,
    )


async def test_unknown_template_returns_404(admin_client, kind):
    unknown_id = "00000000-0000-4000-8000-000000000060"
    for response in (
        await admin_client.get(f"{kind.path}/{unknown_id}"),
        await admin_client.post(
            kind.created_path,
            json=build_create_request_body(
                template_id_key=kind.template_id_key,
                template_id=unknown_id,
                options={},
            ),
        ),
    ):
        validate_response(
            test_response=response,
            expected_error_code=f"{kind.error_prefix}_NOT_FOUND_ERROR",
            expected_status_code=404,
        )


async def test_creating_from_a_malformed_template_id_returns_422(admin_client, kind):
    validate_response(
        test_response=await admin_client.post(
            kind.created_path,
            json=build_create_request_body(
                template_id_key=kind.template_id_key,
                template_id="not-a-uuid",
                options={},
            ),
        ),
        expected_error_code="UNPROCESSABLE_ENTITY_ERROR",
        expected_status_code=422,
    )


async def test_creating_from_a_template_needs_admin_or_operator(
    admin_client, spectator_client, client, kind, template
):
    response = await client.post(
        kind.created_path,
        json=build_create_request_body(
            template_id_key=kind.template_id_key,
            template_id=template[kind.template_id_key],
            options=_defaults(template),
        ),
    )

    if client is spectator_client:
        validate_response(
            test_response=response,
            expected_error_code="FORBIDDEN_ERROR",
            expected_status_code=403,
        )
    else:
        validate_response(
            test_response=response,
            expected_model=kind.created_model,
            expected_status_code=201,
        )


@pytest.mark.parametrize(
    ("options", "error_suffix"),
    [
        ({"nonexistent_option_key": "value"}, "OPTION_NOT_FOUND_ERROR"),
        (None, "OPTION_VALUE_VALIDATION_ERROR"),
    ],
)
async def test_create_rejects_invalid_options(
    admin_client, kind, template, options, error_suffix
):
    # None stands for a wrong-type value of the kind's integer option.
    options = options or {kind.int_option: "not_an_int"}

    validate_response(
        test_response=await _create(admin_client, kind, template, options=options),
        expected_error_code=f"{kind.error_prefix}_{error_suffix}",
        expected_status_code=422,
    )


async def test_created_names_are_explicit_or_generated_never_from_options(
    admin_client, kind, template
):
    """The created object's name and description are display metadata of their own. An
    explicit one is used verbatim; without one the server generates a name. A template
    option called "name" is an ordinary parameter and never becomes the display name."""
    explicit = await _create(
        admin_client,
        kind,
        template,
        options={"name": "value-of-the-name-option"},
        name="the-explicit-name",
        description="the explicit description",
    )
    generated = await _create(
        admin_client, kind, template, options={"name": "value-of-the-name-option"}
    )

    assert explicit.status_code == generated.status_code == 201
    assert explicit.json()["name"] == "the-explicit-name"
    assert explicit.json()["description"] == "the explicit description"
    assert generated.json()["name"] not in ("", "value-of-the-name-option")
    for created in (explicit.json(), generated.json()):
        assert created["parameters"]["name"] == "value-of-the-name-option"


async def test_creating_a_listener_without_a_required_option_returns_422(
    admin_client, load_mock_listener_profiles, services, monkeypatch
):
    # Only the mock listener templates declare required options.
    kind = _KINDS["listener"]
    templates = (await admin_client.get(f"{kind.path}")).json()
    template = next(t for t in templates if t["label"] == kind.label)
    listener_template = services.listener_templates.get(template[kind.template_id_key])
    monkeypatch.setattr(listener_template.options["timeout"], "default_value", None)
    options = _defaults(template)
    del options["timeout"]

    validate_response(
        test_response=await admin_client.post(
            kind.created_path,
            json=build_create_request_body(
                template_id_key=kind.template_id_key,
                template_id=template[kind.template_id_key],
                options=options,
            ),
        ),
        expected_error_code="MISSING_REQUIRED_LISTENER_TEMPLATE_OPTION_ERROR",
        validator_function=lambda r: (
            r.json()["error"]["detail"].keys()
            >= {"listener_template_str", "option_str"}
        ),
        expected_status_code=422,
    )


async def test_creating_a_listener_omitting_required_option_with_default_uses_default(
    admin_client, load_mock_listener_profiles
):
    kind = _KINDS["listener"]
    templates = (await admin_client.get(f"{kind.path}")).json()
    template = next(t for t in templates if t["label"] == kind.label)
    options = _defaults(template)
    del options["timeout"]

    created = validate_response(
        test_response=await admin_client.post(
            kind.created_path,
            json=build_create_request_body(
                template_id_key=kind.template_id_key,
                template_id=template[kind.template_id_key],
                options=options,
            ),
        ),
        expected_model=kind.created_model,
        expected_status_code=201,
    ).json()
    assert (
        created["parameters"]["timeout"]
        == template["options"]["timeout"]["default_value"]
    )
