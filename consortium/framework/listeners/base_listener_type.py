from typing import get_type_hints

from pydantic import BaseModel, JsonValue, ValidationError

from consortium.framework._core.extensions import ExtensionServicesMixin
from consortium.framework._core.framework_exceptions.c2_types_framework_exceptions import (
    EmptyListenerTypeNameError,
    ListenerTypeConfigurationParameterTypeError,
)
from consortium.framework._core.utils import (
    resolve_extension_filepath,
    resolve_validation_error_parameter,
)


class _BaseListenerTypeModel(BaseModel):
    name: str


class BaseListenerType(ExtensionServicesMixin):
    """Defines the category of agents compatible with a specific listener implementation.

    A listener type groups listeners under a shared name, allowing the framework to
    determine which agent types can connect through a particular listener. Declare
    name at the class level; the framework validates it at class definition time.

    Attributes:
        name: Unique identifier for this listener type. Required and must be non-empty.
        registered_compatible_agent_types: Live list of loaded agent type names whose
            templates declare this listener type as compatible.
    """

    name: str

    def __init_subclass__(cls, **kwargs):
        try:
            _BaseListenerTypeModel(
                name=cls.name,
            )
        except ValidationError as exc:
            parameter_name, parameter_type = resolve_validation_error_parameter(
                exc=exc,
                parameter_types=get_type_hints(_BaseListenerTypeModel),
            )
            raise ListenerTypeConfigurationParameterTypeError(
                listener_type_filepath=resolve_extension_filepath(cls),
                parameter_name=parameter_name,
                parameter_type=parameter_type,
            ) from None

        if not isinstance(cls.name, str):
            raise ListenerTypeConfigurationParameterTypeError(
                listener_type_filepath=resolve_extension_filepath(cls),
                parameter_name="name",
                parameter_type="str",
            )
        if not cls.name:
            raise EmptyListenerTypeNameError(
                listener_type_filepath=resolve_extension_filepath(cls),
            )
        super().__init_subclass__(**kwargs)

    def __str__(self) -> str:
        return f"'{self.name}'"

    def __repr__(self) -> str:
        # A repr must not raise: a listener type with no services bound has no C2 types
        # service to read its compatible agent types from.
        registered_compatible_agent_types = (
            self.registered_compatible_agent_types
            if self._services is not None
            else "unbound"
        )
        return (
            f"ListenerType("
            f"name={self.name!r}, "
            f"registered_compatible_agent_types={registered_compatible_agent_types!r}"
            f")"
        )

    @property
    def registered_compatible_agent_types(self) -> list[str]:
        """The names of the loaded agent types compatible with this listener type.

        Worked out live from the agent profiles currently loaded in the server, so it
        follows agent profiles as they are loaded and unloaded.

        Returns:
            A deduplicated list of compatible agent type names, in agent profile load
            order.
        """
        return self.services.c2_types_service.get_compatible_agent_type_names(
            listener_type_name=self.name,
        )

    def to_json(self) -> dict[str, JsonValue]:
        """Serialize the listener type to a JSON-compatible dictionary.

        Returns:
            A dictionary containing the listener type name and the names of the loaded
            agent types compatible with it.
        """
        return {
            "name": self.name,
            "registered_compatible_agent_types": [
                *self.registered_compatible_agent_types
            ],
        }
