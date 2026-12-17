import pytest

from consortium.framework._core.framework_exceptions.agent_templates_framework_exceptions import (
    AgentTemplateValidatingFunctionError,
)
from consortium.framework._core.framework_exceptions.extensions_framework_exceptions import (
    InvalidExtensionLabelError,
)
from consortium.framework._core.framework_exceptions.listener_templates_framework_exceptions import (
    ListenerTemplateValidatingFunctionError,
)
from consortium.framework.agents import (
    BaseAgentGenerator,
    BaseAgentTemplate,
    BaseAgentType,
)
from consortium.framework.event_hooks import BaseEventHook
from consortium.framework.listeners import (
    BaseListener,
    BaseListenerTemplate,
    BaseListenerType,
)
from consortium.framework.options import DictionaryValueOption, ListValueOption
from consortium.framework.plugins import BasePlugin
from consortium.framework.signal_exceptions.options_signal_exceptions import (
    OptionValueValidationError,
)


class _AgentTypeA(BaseAgentType):
    name = "type_a"
    agent_capabilities = set()


class _AgentTypeB(BaseAgentType):
    name = "type_b"
    agent_capabilities = set()


class _SharedAgentGenerator(BaseAgentGenerator):
    agent_generator_build_steps = []


class _ListenerTypeA(BaseListenerType):
    name = "listener_type_a"


class _ListenerTypeB(BaseListenerType):
    name = "listener_type_b"


class _SharedListener(BaseListener):
    async def on_started(self) -> None: ...

    async def on_running(self) -> None: ...

    async def on_stopped(self) -> None: ...

    async def on_cancelled(self) -> None: ...


class _AgentTemplateA(BaseAgentTemplate):
    label = "consortium.agents.binding_a"
    name = "Binding Agent A"
    agent_generator = _SharedAgentGenerator
    agent_type = _AgentTypeA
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
    agent_type = _AgentTypeB
    compatible_listener_types = {"listener_b"}
    options = set()


class _ListenerTemplateA(BaseListenerTemplate):
    label = "consortium.listeners.binding_a"
    name = "Binding Listener A"
    listener = _SharedListener
    listener_type = _ListenerTypeA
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
    listener_type = _ListenerTypeB
    options = set()

    def resolve_listener_endpoint(self, parameters) -> str:
        return ""


def test_shared_agent_generator_class_binds_per_instance():
    template_a = _AgentTemplateA()
    template_b = _AgentTemplateB()

    generator_a = template_a.create_agent_generator()
    generator_b = template_b.create_agent_generator()

    assert generator_a.creating_agent_template is template_a
    assert generator_b.creating_agent_template is template_b
    assert generator_a.agent_type is _AgentTypeA
    assert generator_b.agent_type is _AgentTypeB
    assert generator_a.compatible_listener_types == {"listener_a"}
    assert generator_b.compatible_listener_types == {"listener_b"}


def test_shared_listener_class_binds_per_instance():
    template_a = _ListenerTemplateA()
    template_b = _ListenerTemplateB()

    listener_a = template_a.create_listener()
    listener_b = template_b.create_listener()

    assert listener_a.creating_listener_template is template_a
    assert listener_b.creating_listener_template is template_b
    assert listener_a.listener_type is _ListenerTypeA
    assert listener_b.listener_type is _ListenerTypeB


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
    template = template_cls()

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
    template = template_cls()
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


# Every kind of extension refuses an invalid label with its own error. The template
# bodies are otherwise valid, so the label is the only thing wrong.
_VALID_TEMPLATE_BODIES = {
    BaseAgentTemplate: {
        "agent_generator": _SharedAgentGenerator,
        "agent_type": _AgentTypeA,
        "compatible_listener_types": {"listener_a"},
        "options": set(),
    },
    BaseListenerTemplate: {
        "listener": _SharedListener,
        "listener_type": _ListenerTypeA,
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
