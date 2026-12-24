from dataclasses import dataclass

from consortium.framework._core.extensions import is_valid_extension_label
from consortium.framework.framework_exceptions.agent_handlers_framework_exceptions import (
    InvalidCapabilityReferenceError,
)


@dataclass(frozen=True, init=False)
class CapabilityReference:
    """Reuses the capabilities of another agent handler, named by its label.

    Goes in the `capabilities` of a
    [`BaseAgentHandler`][consortium.framework.agents.BaseAgentHandler], next to its own
    capability classes. The label must also be in the handler's
    `extension_dependencies`. The capabilities are added when the handler is loaded.

    Attributes:
        handler_label: The label of the agent handler to reuse capabilities from.
        include: The names of the only capabilities to reuse, or `None`.
        exclude: The names of the capabilities not to reuse, or `None`.
    """

    handler_label: str
    include: frozenset[str] | None
    exclude: frozenset[str] | None

    def __init__(
        self,
        handler_label: str,
        include: str | set[str] | frozenset[str] | None = None,
        exclude: str | set[str] | frozenset[str] | None = None,
    ):
        """References every capability of a handler, or some of them.

        Args:
            handler_label: The label of the agent handler to reuse capabilities from.
            include: The name or names of the only capabilities to reuse. Cannot be
                empty, or given together with `exclude`.
            exclude: The name or names of the capabilities not to reuse.

        Raises:
            InvalidCapabilityReferenceError: If an argument is invalid.
        """
        if not isinstance(handler_label, str) or not is_valid_extension_label(
            label=handler_label
        ):
            raise InvalidCapabilityReferenceError(
                handler_label=handler_label,
                reason="The handler label is not a valid extension label.",
            )
        if include is not None and exclude is not None:
            raise InvalidCapabilityReferenceError(
                handler_label=handler_label,
                reason="Only one of `include` and `exclude` can be given.",
            )

        # The class is frozen, so its fields can only be set through `object`.
        object.__setattr__(self, "handler_label", handler_label)
        for parameter_name, names in (("include", include), ("exclude", exclude)):
            if isinstance(names, str):
                names = {names}
            if names is not None and (
                not isinstance(names, (set, frozenset))
                or not all(isinstance(name, str) and name for name in names)
            ):
                raise InvalidCapabilityReferenceError(
                    handler_label=handler_label,
                    reason=(
                        f"`{parameter_name}` must be a capability name or a set of "
                        f"them, and a name must be a non-empty string."
                    ),
                )
            object.__setattr__(
                self, parameter_name, None if names is None else frozenset(names)
            )
        if self.include is not None and not self.include:
            raise InvalidCapabilityReferenceError(
                handler_label=handler_label,
                reason="`include` must name at least one capability.",
            )
