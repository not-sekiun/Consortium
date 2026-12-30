from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from consortium.framework.agents import (
    BaseAgentGenerator,
    BaseAgentGeneratorBuildStep,
    BaseAgentTemplate,
)
from consortium.framework.event_hooks import BaseEventHook
from consortium.framework.framework_exceptions.agent_templates_framework_exceptions import (
    AgentTemplateOptionValueValidationError,
    AgentTemplateValidatingFunctionError,
    EmptyTemplateAgentTypeNameError,
)
from consortium.framework.framework_exceptions.extensions_framework_exceptions import (
    InvalidExtensionConfigurationParameterTypeError,
    InvalidExtensionLabelError,
)
from consortium.framework.framework_exceptions.listener_templates_framework_exceptions import (
    EmptyListenerTypeNameError,
    ListenerTemplateOptionValueValidationError,
    ListenerTemplateValidatingFunctionError,
)
from consortium.framework.listeners import (
    BaseListener,
    BaseListenerTemplate,
)
from consortium.framework.options import (
    DictionaryValueOption,
    ListValueOption,
    SingleValueOption,
)
from consortium.framework.plugins import BasePlugin
from consortium.framework.signal_exceptions.options_signal_exceptions import (
    OptionValueValidationError,
)
from tests.extension_services_helpers import make_extension_services


class _SharedAgentGenerator(BaseAgentGenerator):
    agent_generator_build_steps = []


class _SharedListener(BaseListener):
    async def on_started(self) -> None: ...

    async def on_running(self) -> None: ...

    async def on_stopped(self) -> None: ...

    async def on_cancelled(self) -> None: ...


class _AgentTemplateA(BaseAgentTemplate):
    label = "consortium.agents.binding_a"
    name = "Binding Agent A"
    agent_generator = _SharedAgentGenerator
    agent_type = "type_a"
    compatible_listener_types = {"listener_a"}
    options = {
        ListValueOption("flags", required=False, default_value=["initial"]),
        DictionaryValueOption(
            "settings", required=False, default_value={"mode": "initial"}
        ),
    }


class _AgentTemplateB(BaseAgentTemplate):
    label = "consortium.agents.binding_b"
    name = "Binding Agent B"
    agent_generator = _SharedAgentGenerator
    agent_type = "type_b"
    compatible_listener_types = {"listener_b"}
    options = set()


class _ListenerTemplateA(BaseListenerTemplate):
    label = "consortium.listeners.binding_a"
    name = "Binding Listener A"
    listener = _SharedListener
    listener_type = "listener_type_a"
    options = {
        ListValueOption("flags", required=False, default_value=["initial"]),
        DictionaryValueOption(
            "settings", required=False, default_value={"mode": "initial"}
        ),
    }

    def resolve_listener_endpoint(self, parameters) -> str:
        return ""


class _ListenerTemplateB(BaseListenerTemplate):
    label = "consortium.listeners.binding_b"
    name = "Binding Listener B"
    listener = _SharedListener
    listener_type = "listener_type_b"
    options = set()

    def resolve_listener_endpoint(self, parameters) -> str:
        return ""


# A template built outside the server, given the services the server would bind, so the
# generators and listeners it creates get theirs.
def _bound[T](template: T, **services) -> T:
    template._services = make_extension_services(**services)
    return template


def test_shared_agent_generator_class_binds_per_instance():
    template_a = _bound(_AgentTemplateA())
    template_b = _bound(_AgentTemplateB())

    generator_a = template_a.create_agent_generator()
    generator_b = template_b.create_agent_generator()

    assert generator_a.creating_agent_template is template_a
    assert generator_b.creating_agent_template is template_b
    assert generator_a.agent_type == "type_a"
    assert generator_b.agent_type == "type_b"
    assert generator_a.compatible_listener_types == {"listener_a"}
    assert generator_b.compatible_listener_types == {"listener_b"}


def test_shared_listener_class_binds_per_instance():
    template_a = _bound(_ListenerTemplateA())
    template_b = _bound(_ListenerTemplateB())

    listener_a = template_a.create_listener()
    listener_b = template_b.create_listener()

    assert listener_a.creating_listener_template is template_a
    assert listener_b.creating_listener_template is template_b
    assert listener_a.listener_type == "listener_type_a"
    assert listener_b.listener_type == "listener_type_b"


@pytest.mark.anyio
async def test_each_created_generator_stores_payloads_under_its_own_template():
    payloads_service = AsyncMock()
    for template in (
        _bound(_AgentTemplateA(), payloads=payloads_service),
        _bound(_AgentTemplateB(), payloads=payloads_service),
    ):
        generator = template.create_agent_generator()

        await generator.services.agent_templates_payloads.create_file(
            build_parameters={}, content=b"payload"
        )

        stored_under = payloads_service.create_file.await_args.kwargs[
            "agent_template_id"
        ]
        assert stored_under == template.agent_template_id


class _StoringBuildStep(BaseAgentGeneratorBuildStep):
    name = "Store"


class _StoringAgentGenerator(BaseAgentGenerator):
    agent_generator_build_steps = [_StoringBuildStep]


class _StoringAgentTemplate(_AgentTemplateB):
    label = "consortium.agents.storing"
    agent_generator = _StoringAgentGenerator


@pytest.mark.anyio
async def test_a_build_step_stores_payloads_under_its_generators_template():
    payloads_service = AsyncMock()
    template = _bound(_StoringAgentTemplate(), payloads=payloads_service)
    (build_step,) = template.create_agent_generator().agent_generator_build_steps

    await build_step.services.agent_templates_payloads.create_file(
        build_parameters={}, content=b"payload"
    )

    stored_under = payloads_service.create_file.await_args.kwargs["agent_template_id"]
    assert stored_under == template.agent_template_id


def test_each_created_listener_sees_only_its_own_connected_agents():
    agents = []
    template = _bound(
        _ListenerTemplateA(),
        agents=SimpleNamespace(
            get_all=lambda listener_id, **_: [
                agent
                for agent in agents
                if agent.connected_listener.listener_id == listener_id
            ]
        ),
    )
    first = template.create_listener()
    second = template.create_listener()
    agent = SimpleNamespace(connected_listener=first)
    agents.append(agent)

    assert first.connected_agents == [agent]
    assert second.connected_agents == []


class _ListenerSeeingItsTemplate(_SharedListener):
    def __init__(self, **arguments) -> None:
        # An author's constructor may read its template, as listener_type does.
        self.template_seen_in_init = self.creating_listener_template
        super().__init__(**arguments)


class _GeneratorSeeingItsTemplate(_SharedAgentGenerator):
    def __init__(self, **arguments) -> None:
        self.template_seen_in_init = self.creating_agent_template
        super().__init__(**arguments)


class _ListenerTemplateSeen(_ListenerTemplateB):
    label = "consortium.listeners.binding_seen"
    listener = _ListenerSeeingItsTemplate


class _AgentTemplateSeen(_AgentTemplateB):
    label = "consortium.agents.binding_seen"
    agent_generator = _GeneratorSeeingItsTemplate


@pytest.mark.parametrize(
    ("template_cls", "create_method"),
    [
        (_AgentTemplateSeen, "create_agent_generator"),
        (_ListenerTemplateSeen, "create_listener"),
    ],
)
def test_the_creating_template_is_bound_before_the_constructor_runs(
    template_cls, create_method
):
    template = _bound(template_cls())

    created = getattr(template, create_method)()

    assert created.template_seen_in_init is template


@pytest.mark.parametrize(
    ("template_cls", "create_method"),
    [
        (_AgentTemplateA, "create_agent_generator"),
        (_ListenerTemplateA, "create_listener"),
    ],
)
def test_template_copies_mutable_defaults_per_instance(template_cls, create_method):
    template = _bound(template_cls())
    first = getattr(template, create_method)()
    second = getattr(template, create_method)()

    first.parameters["flags"].append("first-only")
    first.parameters["settings"]["mode"] = "first-only"

    assert second.parameters == {"flags": ["initial"], "settings": {"mode": "initial"}}
    assert template.options["flags"].default_value == ["initial"]
    assert template.options["settings"].default_value == {"mode": "initial"}


def test_agent_template_validation_signal_is_translated():
    class _ValidatingAgentTemplate(_AgentTemplateB):
        label = "consortium.agents.validating"
        name = "Validating Agent"

        @staticmethod
        def validating_function(_parameters):
            raise OptionValueValidationError(
                message="The agent template options are incompatible.",
                detail={"reason": "incompatible"},
            )

    template = _ValidatingAgentTemplate()

    with pytest.raises(AgentTemplateValidatingFunctionError) as exc_info:
        template.create_agent_generator(parameters={})

    assert "Validating Agent" in exc_info.value.message
    assert "agent template options are incompatible" in exc_info.value.message
    assert exc_info.value.detail == {"reason": "incompatible"}


def test_listener_template_validation_signal_is_translated():
    class _ValidatingListenerTemplate(_ListenerTemplateB):
        label = "consortium.listeners.validating"
        name = "Validating Listener"

        @staticmethod
        def validating_function(_parameters):
            raise OptionValueValidationError(
                message="The listener template options are incompatible.",
                detail={"reason": "incompatible"},
            )

    template = _ValidatingListenerTemplate()

    with pytest.raises(ListenerTemplateValidatingFunctionError) as exc_info:
        template.create_listener(parameters={})

    assert "Validating Listener" in exc_info.value.message
    assert "listener template options are incompatible" in exc_info.value.message
    assert exc_info.value.detail == {"reason": "incompatible"}


def _refuse_port(_value):
    raise OptionValueValidationError(message="Reserved.", detail={"allowed": [8080]})


class _PortAgentTemplate(_AgentTemplateB):
    label = "consortium.agents.port"
    options = {
        SingleValueOption(
            "port", required=True, value_type=int, validating_function=_refuse_port
        )
    }


class _PortListenerTemplate(_ListenerTemplateB):
    label = "consortium.listeners.port"
    options = {
        SingleValueOption(
            "port", required=True, value_type=int, validating_function=_refuse_port
        )
    }


# The validating function of one option, unlike the ones above.
@pytest.mark.parametrize(
    ("create", "error"),
    [
        (
            _PortAgentTemplate().create_agent_generator,
            AgentTemplateOptionValueValidationError,
        ),
        (
            _PortListenerTemplate().create_listener,
            ListenerTemplateOptionValueValidationError,
        ),
    ],
    ids=["agent-template", "listener-template"],
)
def test_a_rejected_option_value_carries_the_detail_of_its_validating_function(
    create, error
):
    with pytest.raises(error) as exc_info:
        create(parameters={"port": 22})

    assert exc_info.value.detail["option_value"] == 22
    assert exc_info.value.detail["error_detail"] == {"allowed": [8080]}


class _NullableOptionsAgentTemplate(_AgentTemplateB):
    label = "consortium.agents.nullable_options"
    options = {
        SingleValueOption(
            "with_default", required=False, default_value=1.0, value_type=float
        ),
        SingleValueOption(
            "without_default", required=False, default_value=None, value_type=str
        ),
    }


class _NullableOptionsListenerTemplate(_ListenerTemplateB):
    label = "consortium.listeners.nullable_options"
    options = {
        SingleValueOption(
            "with_default", required=False, default_value=1.0, value_type=float
        ),
        SingleValueOption(
            "without_default", required=False, default_value=None, value_type=str
        ),
    }


@pytest.mark.parametrize(
    ("create", "error"),
    [
        (
            _bound(_NullableOptionsAgentTemplate()).create_agent_generator,
            AgentTemplateOptionValueValidationError,
        ),
        (
            _bound(_NullableOptionsListenerTemplate()).create_listener,
            ListenerTemplateOptionValueValidationError,
        ),
    ],
    ids=["agent-template", "listener-template"],
)
def test_optional_option_with_concrete_default_rejects_none_while_unset_default_allows_it(
    create, error
):
    created = create(parameters={"without_default": None})
    assert created.parameters == {"with_default": 1.0, "without_default": None}

    with pytest.raises(error):
        create(parameters={"with_default": None})


# Every kind of extension refuses an invalid label with its own error. The template
# bodies are otherwise valid, so the label is the only thing wrong.
_VALID_TEMPLATE_BODIES = {
    BaseAgentTemplate: {
        "agent_generator": _SharedAgentGenerator,
        "agent_type": "type_a",
        "compatible_listener_types": {"listener_a"},
        "options": set(),
    },
    BaseListenerTemplate: {
        "listener": _SharedListener,
        "listener_type": "listener_type_a",
        "options": set(),
        "resolve_listener_endpoint": lambda self, parameters: "",
    },
}


@pytest.mark.parametrize(
    "base",
    [BasePlugin, BaseEventHook, BaseAgentTemplate, BaseListenerTemplate],
)
def test_each_kind_refuses_an_invalid_label(base):
    body = {**_VALID_TEMPLATE_BODIES.get(base, {}), "__module__": __name__}
    # The same body with a valid label is accepted.
    type("_GoodLabel", (base,), {**body, "label": "tests.good_label"})

    with pytest.raises(InvalidExtensionLabelError, match="'bad label'"):
        type("_BadLabel", (base,), {**body, "label": "bad label"})


@pytest.mark.parametrize(
    ("listener_type", "error"),
    [
        ("", EmptyListenerTypeNameError),
        (123, InvalidExtensionConfigurationParameterTypeError),
    ],
)
def test_a_listener_template_refuses_an_invalid_listener_type(listener_type, error):
    body = {
        **_VALID_TEMPLATE_BODIES[BaseListenerTemplate],
        "__module__": __name__,
        "label": "tests.bad_listener_type",
        "listener_type": listener_type,
    }
    with pytest.raises(error):
        type("_BadListenerType", (BaseListenerTemplate,), body)


@pytest.mark.parametrize(
    ("agent_type", "error"),
    [
        ("", EmptyTemplateAgentTypeNameError),
        (123, InvalidExtensionConfigurationParameterTypeError),
    ],
)
def test_an_agent_template_refuses_an_invalid_agent_type(agent_type, error):
    body = {
        **_VALID_TEMPLATE_BODIES[BaseAgentTemplate],
        "__module__": __name__,
        "label": "tests.bad_agent_type",
        "agent_type": agent_type,
    }
    with pytest.raises(error):
        type("_BadAgentType", (BaseAgentTemplate,), body)
