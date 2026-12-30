import copy
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from consortium.api.models.agent_template_models import AgentTemplateModel
from consortium.api.models.listener_template_models import ListenerTemplateModel
from consortium.api.models.option_models import OptionModel


# A template an interpreter is using: what the server sent about it, which does not
# change, and the option values set in the interpreter so far, which start at each
# option's default and are sent when a listener or agent generator is created from it.
@dataclass(eq=False)
class TemplateInUse:
    template_id: UUID
    name: str
    options: dict[str, OptionModel]
    option_values: dict[str, Any] = field(init=False)
    # The values that each change replaced, by option name and with the last change at
    # the end, for undoing them one at a time.
    history: list[dict[str, Any]] = field(init=False, default_factory=list)

    def __post_init__(self) -> None:
        self.option_values = {
            option_name: copy.deepcopy(option.default_value)
            for option_name, option in self.options.items()
        }

    @classmethod
    def from_listener_template(
        cls, listener_template: ListenerTemplateModel
    ) -> TemplateInUse:
        return cls(
            template_id=listener_template.listener_template_id,
            name=listener_template.name,
            options=listener_template.options,
        )

    @classmethod
    def from_agent_template(cls, agent_template: AgentTemplateModel) -> TemplateInUse:
        return cls(
            template_id=agent_template.agent_template_id,
            name=agent_template.name,
            options=agent_template.options,
        )
