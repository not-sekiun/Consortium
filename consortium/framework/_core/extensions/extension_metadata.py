import re
from typing import Any

from packaging import requirements, specifiers, version
from pydantic import BaseModel, ValidationError

from consortium.framework._core.framework_exceptions.extensions_framework_exceptions import (
    EmptyExtensionLabelError,
    InvalidExtensionConfigurationParameterTypeError,
    InvalidExtensionDependencyVersionSpecifierError,
    InvalidExtensionLabelError,
    InvalidExtensionVersionError,
    InvalidFrameworkVersionSpecifierError,
    MissingExtensionConfigurationParameterError,
)
from consortium.framework._core.utils import (
    resolve_extension_filepath,
    resolve_validation_error_parameter,
)

# ASCII letters, digits, ".", "_" and "-", starting and ending with a letter or digit. This
# is the grammar of a PEP 508 distribution name, so every label can be named in another
# extension's `extension_dependencies`. `packaging` parses names more leniently (it
# accepts a trailing "_"), so dependency names are checked against it as well.
_EXTENSION_LABEL_PATTERN = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?")


def is_valid_extension_label(label: str) -> bool:
    """Returns whether `label` is a valid extension label.

    A label may contain only ASCII letters, digits, ".", "_" and "-", and must start and
    end with a letter or digit.
    """
    return _EXTENSION_LABEL_PATTERN.fullmatch(label) is not None


def _as_declared_value(value: Any) -> Any:
    # `_validate_metadata` coerces some declarations in place: a version string becomes a
    # `Version`, a framework specifier a `SpecifierSet` and each dependency entry a
    # `Requirement`. A subclass inherits those already coerced values and is validated
    # again by its own `__init_subclass__`, where they no longer match the declared
    # `str` types. Mapping them back to the string form they were declared in makes
    # validation idempotent: parsing a coerced value's string yields an equal value, so
    # the subclass ends up with the same metadata as the parent.
    if isinstance(
        value,
        (version.Version, specifiers.SpecifierSet, requirements.Requirement),
    ):
        return str(value)
    if isinstance(value, (set, frozenset)):
        return {_as_declared_value(item) for item in value}
    return value


class ExtensionMetadataModel(BaseModel):
    label: str
    name: str | None = None
    description: str = ""
    version: str | None = None
    compatible_framework_version: str | None = None
    authors: set[str] = set()
    extension_dependencies: set[str] = set()


class ExtensionMetadata:
    _extension_metadata_model = ExtensionMetadataModel
    label: str
    name: str | None = None
    description: str = ""
    version: str | None = None
    compatible_framework_version: str | None = None
    authors: set[str] | None = None
    extension_dependencies: set[str] | None = None

    @classmethod
    def _get_metadata_fields(cls) -> dict[str, Any]:
        return {
            key: _as_declared_value(getattr(cls, key))
            for key in cls._extension_metadata_model.model_fields.keys()
            if hasattr(cls, key)
        }

    @classmethod
    def _validate_metadata(cls):
        cls.authors = cls.authors or set()
        cls.extension_dependencies = cls.extension_dependencies or set()
        # Third-party dependencies get added in when the extension is loaded if it
        # declared any in its `pyproject.toml` file
        cls.third_party_dependencies = set()

        # Use the module filepath as a reference to the extension if its label is not
        # defined
        extension_str = (
            cls.label
            if hasattr(cls, "label")
            else f"{cls.__name__} ({resolve_extension_filepath(cls)})"
        )
        expected_attrs_and_types_map = {
            name: field.annotation
            for name, field in cls._extension_metadata_model.model_fields.items()
        }

        # Check all attributes exist
        for attr in expected_attrs_and_types_map.keys():
            if not hasattr(cls, attr):
                raise MissingExtensionConfigurationParameterError(
                    extension_str=extension_str,
                    parameter_name=attr,
                )

        # Check all class attributes are of the expected type. The semantic checks below
        # read from this same mapping rather than off the class, so a subclass that
        # inherited its parent's coerced values is parsed from their declared string
        # form instead of being handed a `Version`/`SpecifierSet`/`Requirement`.
        metadata_fields = cls._get_metadata_fields()
        try:
            cls._extension_metadata_model(
                **metadata_fields,
            )
        except ValidationError as exc:
            # A model level error carries an empty location, so fall back to the first
            # declared field rather than reporting no field at all.
            parameter_name, parameter_type = resolve_validation_error_parameter(
                exc=exc,
                parameter_types=expected_attrs_and_types_map,
                fallback_parameter_name=next(iter(metadata_fields), "label"),
            )
            raise InvalidExtensionConfigurationParameterTypeError(
                extension_str=extension_str,
                parameter_name=parameter_name,
                parameter_type=parameter_type,
            ) from None

        # Perform semantic checking of specific attributes and reassign as needed
        if not cls.label:
            raise EmptyExtensionLabelError(
                extension_filepath=resolve_extension_filepath(cls),
            )
        if not is_valid_extension_label(cls.label):
            raise InvalidExtensionLabelError(
                extension_filepath=resolve_extension_filepath(cls),
                label=cls.label,
            )
        cls.name = cls.label if cls.name is None else cls.name
        declared_version = metadata_fields.get("version")
        try:
            cls.version = (
                version.Version(declared_version) if declared_version else None
            )
        except version.InvalidVersion:
            raise InvalidExtensionVersionError(
                extension_str=cls.label,
                version=declared_version,
            ) from None
        declared_framework_version = metadata_fields.get("compatible_framework_version")
        try:
            cls.compatible_framework_version = (
                specifiers.SpecifierSet(declared_framework_version)
                if declared_framework_version
                else None
            )
        except specifiers.InvalidSpecifier:
            raise InvalidFrameworkVersionSpecifierError(
                framework_version_specifier=declared_framework_version,
                extension_str=cls.label,
            ) from None
        # A dependency names another extension by its label, matched exactly (case
        # and separators included, with no PEP 503 normalization), optionally with a
        # version specifier. Extras, markers and URLs mean nothing for an extension;
        # `packaging` leaves `extras` empty for `label[]`, so the bracket is looked for
        # in the entry itself.
        new_dependencies = set()
        for entry in metadata_fields.get("extension_dependencies", set()):
            try:
                dependency = requirements.Requirement(entry)
            except requirements.InvalidRequirement:
                dependency = None
            if (
                dependency is None
                or not is_valid_extension_label(dependency.name)
                or "[" in entry
                or dependency.marker is not None
                or dependency.url is not None
            ):
                raise InvalidExtensionDependencyVersionSpecifierError(
                    extension_str=cls.label,
                    invalid_dependency_entry=entry,
                ) from None
            new_dependencies.add(dependency)

        cls.extension_dependencies = new_dependencies
