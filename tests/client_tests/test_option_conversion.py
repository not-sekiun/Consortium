import pytest

from consortium.api.models.enums import OptionType
from consortium.api.models.option_models import (
    ChoiceValueOptionModel,
    DictionaryValueOptionModel,
    ListValueOptionModel,
    SingleValueOptionModel,
    ToggleableChoicesValueOptionModel,
)
from consortium.client.utils.options_utils import (
    convert_option_value_strings_to_option_value,
)
from tests.client_tests.wire_payloads import wire_payload

_OPTION_MODELS = {
    OptionType.SINGLE_VALUE_OPTION: SingleValueOptionModel,
    OptionType.LIST_VALUE_OPTION: ListValueOptionModel,
    OptionType.CHOICE_VALUE_OPTION: ChoiceValueOptionModel,
    OptionType.TOGGLEABLE_CHOICES_VALUE_OPTION: ToggleableChoicesValueOptionModel,
    OptionType.DICTIONARY_VALUE_OPTION: DictionaryValueOptionModel,
}


def _convert(option_type, values, value_type=None, flag=None, choices=None):
    model = _OPTION_MODELS[option_type]
    fields = {"name": "setting", "option_type": option_type}
    # Choice and toggleable choices options have no value type.
    if "value_type" in model.model_fields:
        fields["value_type"] = value_type
    if choices is not None:
        fields["available_values"] = choices
    option = model.model_validate(wire_payload(model, **fields))
    return convert_option_value_strings_to_option_value(option, values, flag)


@pytest.mark.parametrize(
    ("value_type", "flag", "values", "expected"),
    [
        ("int", None, ["http", "80"], {"http": 80}),
        (None, "int", ["http", "80"], {"http": 80}),
        ("str", "int", ["http", "80"], {"http": 80}),
        ("int", "float", ["http", "80.5"], {"http": 80.5}),
        ("int", "bool", ["http", "true"], {"http": True}),
        ("int", "float", ["http", "80:int"], {"http": 80}),
        ("int", None, ["http", "eighty:str"], {"http": "eighty"}),
        ("int", "int", ["http:str", "80"], {"http": 80}),
        ("int", None, ["http:port", "80"], {"http:port": 80}),
        (None, None, ["http", "80"], {"http": "80"}),
        ("int", None, ["http", "80", "https", "443"], {"http": 80, "https": 443}),
    ],
)
def test_dictionary_conversion_types_values_without_typing_keys(
    value_type, flag, values, expected
):
    name, result = _convert(
        OptionType.DICTIONARY_VALUE_OPTION, values, value_type, flag
    )

    assert name == "setting"
    assert result == expected
    assert all(isinstance(key, str) for key in result)
    assert all(type(result[key]) is type(value) for key, value in expected.items())


@pytest.mark.parametrize("annotation", ["int", "float", "bool"])
def test_dictionary_keys_reject_explicit_non_string_annotations(annotation):
    with pytest.raises(ValueError, match="All keys for dictionary options must"):
        _convert(
            OptionType.DICTIONARY_VALUE_OPTION,
            [f"http:{annotation}", "80"],
            value_type="int",
            flag="str",
        )


@pytest.mark.parametrize(
    ("values", "flag", "expected"),
    [
        (["true"], "bool", {"alpha": True, "beta": True}),
        (["false"], "bool", {"alpha": False, "beta": False}),
        (["true:bool"], None, {"alpha": True, "beta": True}),
        (["false:bool", "alpha"], None, {"alpha": False, "beta": True}),
        (["false", "alpha"], "bool", {"alpha": False, "beta": True}),
        (["true", "alpha", "beta"], "bool", {"alpha": True, "beta": True}),
        (["alpha"], None, {"alpha": True, "beta": False}),
        (["alpha:str"], "bool", {"alpha": True, "beta": False}),
        (["true", "alpha:str"], "bool", {"alpha": True, "beta": False}),
    ],
)
def test_toggle_flags_apply_to_the_boolean_without_typing_choice_names(
    values, flag, expected
):
    name, result = _convert(
        OptionType.TOGGLEABLE_CHOICES_VALUE_OPTION,
        values,
        flag=flag,
        choices=["alpha", "beta"],
    )

    assert name == "setting"
    assert result == expected
    assert all(type(value) is bool for value in result.values())


def test_toggle_choice_identifiers_ignore_schema_value_types():
    assert _convert(
        OptionType.TOGGLEABLE_CHOICES_VALUE_OPTION,
        ["alpha"],
        value_type="int",
        choices=["alpha", "beta"],
    ) == ("setting", {"alpha": True, "beta": False})


def test_toggle_all_preserves_declared_choice_names_with_annotation_suffixes():
    assert _convert(
        OptionType.TOGGLEABLE_CHOICES_VALUE_OPTION,
        ["true"],
        flag="bool",
        choices=["alpha:int", "beta:str"],
    ) == ("setting", {"alpha:int": True, "beta:str": True})


@pytest.mark.parametrize("annotation", ["int", "float", "bool"])
def test_toggle_choices_reject_explicit_non_string_annotations(annotation):
    with pytest.raises(ValueError, match="All choices for toggleable options must"):
        _convert(
            OptionType.TOGGLEABLE_CHOICES_VALUE_OPTION,
            ["true", f"alpha:{annotation}"],
            flag="bool",
            choices=["alpha", "beta"],
        )


def test_toggle_choices_still_require_available_identifiers():
    with pytest.raises(ValueError, match="not a valid choice"):
        _convert(
            OptionType.TOGGLEABLE_CHOICES_VALUE_OPTION,
            ["false", "missing"],
            flag="bool",
            choices=["alpha", "beta"],
        )


@pytest.mark.parametrize(
    "option_type", [OptionType.SINGLE_VALUE_OPTION, OptionType.LIST_VALUE_OPTION]
)
def test_scalar_type_precedence_still_applies_to_values(option_type):
    expected = 12 if option_type == OptionType.SINGLE_VALUE_OPTION else [12]
    assert _convert(option_type, ["12:int"], value_type="bool", flag="float") == (
        "setting",
        expected,
    )


def test_dictionary_type_override_warning_reports_resolved_type(monkeypatch):
    warnings = []
    monkeypatch.setattr(
        "consortium.client.utils.options_utils.print_warning", warnings.append
    )

    name, result = _convert(
        OptionType.DICTIONARY_VALUE_OPTION,
        ["http", "eighty:str"],
        value_type="int",
    )

    assert (name, result) == ("setting", {"http": "eighty"})
    assert len(warnings) == 1
    assert "user supplied type 'str'" in warnings[0]
    assert "user supplied type 'eighty'" not in warnings[0]
