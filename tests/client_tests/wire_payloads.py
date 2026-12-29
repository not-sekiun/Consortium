"""Valid wire payloads for client tests.

The REPL validates server responses against `consortium.api.models`, so a fake server
must send complete payloads. `wire_payload(Model, **fields)` returns the JSON of a valid
`Model`: the given fields, and a placeholder for every other required field. A nested
model field given as a dict is completed the same way.
"""

import datetime
import enum
import types
import typing
import uuid
from typing import Any

from pydantic import BaseModel

_PLACEHOLDER_DATETIME = datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC)


def wire_payload(model: type[BaseModel], **fields: Any) -> dict[str, Any]:
    return model.model_validate(_complete(model, fields)).model_dump(mode="json")


def _complete(model: type[BaseModel], fields: dict[str, Any]) -> dict[str, Any]:
    unknown = fields.keys() - model.model_fields.keys()
    if unknown:
        raise TypeError(f"{model.__name__} has no fields {sorted(unknown)}")
    completed = {}
    for name, field in model.model_fields.items():
        if name in fields:
            completed[name] = _complete_value(field.annotation, fields[name])
        elif field.is_required():
            completed[name] = _placeholder(field.annotation)
    if (
        model.__name__ == "AgentModel"
        and "supported_capabilities" not in fields
        and isinstance(completed.get("capabilities"), dict)
    ):
        completed["supported_capabilities"] = sorted(completed["capabilities"].keys())
    return completed


def _complete_value(annotation: Any, value: Any) -> Any:
    origin = typing.get_origin(annotation)
    arguments = typing.get_args(annotation)
    if origin in (typing.Union, types.UnionType):
        if value is None:
            return None
        members = [member for member in arguments if member is not type(None)]
        return _complete_value(_union_member(members, value), value)
    if origin is typing.Annotated:
        return _complete_value(arguments[0], value)
    if origin is dict and isinstance(value, dict):
        return {key: _complete_value(arguments[1], item) for key, item in value.items()}
    if origin is list and isinstance(value, list):
        return [_complete_value(arguments[0], item) for item in value]
    if (
        isinstance(annotation, type)
        and issubclass(annotation, BaseModel)
        and isinstance(value, dict)
    ):
        return _complete(annotation, value)
    return value


# The first member that can hold `value`: for a dict, a model having all of its keys
# whose literal fields (a discriminator such as `option_type`) match the dict.
def _union_member(members: list[Any], value: Any) -> Any:
    if isinstance(value, dict):
        for member in members:
            model = _model(member)
            if model is not None and _can_hold(model, value):
                return member
    return members[0]


def _can_hold(model: type[BaseModel], value: dict[str, Any]) -> bool:
    if not value.keys() <= model.model_fields.keys():
        return False
    for name, item in value.items():
        annotation = model.model_fields[name].annotation
        if typing.get_origin(annotation) is typing.Literal:
            if item not in typing.get_args(annotation):
                return False
    return True


def _model(annotation: Any) -> type[BaseModel] | None:
    if typing.get_origin(annotation) is typing.Annotated:
        annotation = typing.get_args(annotation)[0]
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return annotation
    return None


def _placeholder(annotation: Any) -> Any:
    origin = typing.get_origin(annotation)
    arguments = typing.get_args(annotation)
    if origin in (typing.Union, types.UnionType):
        if type(None) in arguments:
            return None
        return _placeholder(arguments[0])
    if origin is typing.Annotated:
        return _placeholder(arguments[0])
    if origin is typing.Literal:
        return arguments[0]
    if origin in (list, tuple, set, frozenset):
        return []
    if origin is dict:
        return {}
    if isinstance(annotation, type):
        if issubclass(annotation, BaseModel):
            return _complete(annotation, {})
        if issubclass(annotation, enum.Enum):
            return next(iter(annotation)).value
        if issubclass(annotation, bool):
            return False
        if issubclass(annotation, int | float):
            return 0
        if issubclass(annotation, str):
            return "placeholder"
        if issubclass(annotation, uuid.UUID):
            return str(uuid.uuid4())
        if issubclass(annotation, datetime.datetime):
            return _PLACEHOLDER_DATETIME.isoformat()
    # UUID4 and similar pydantic aliases are Annotated types.
    metadata_origin = getattr(annotation, "__origin__", None)
    if metadata_origin is not None:
        return _placeholder(metadata_origin)
    if annotation is Any:
        return None
    raise TypeError(f"No placeholder for {annotation!r}")


# The model a server response validates into, for code that takes the typed models.
def wire_model[ModelT: BaseModel](model: type[ModelT], **fields: Any) -> ModelT:
    return model.model_validate(wire_payload(model, **fields))
