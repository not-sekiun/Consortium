import pytest

from consortium.framework.framework_exceptions.options_framework_exceptions import (
    OptionConfigurationError,
    OptionValueValidationError,
)
from consortium.framework.options import (
    ChoiceValueOption,
    DictionaryValueOption,
    ListValueOption,
    SingleValueOption,
    ToggleableChoicesValueOption,
)
from consortium.framework.signal_exceptions.options_signal_exceptions import (
    OptionValueValidationError as OptionValueValidationSignal,
)


# An extension author's validating function signals rejection by raising the public
# signal exception; the option must surface it as its own validation error.
def _reject_forbidden(value):
    if str(value).startswith("forb"):
        raise OptionValueValidationSignal(message="forbidden value")


def _multiline_validator(_value):
    """
    This is a multiline
    test docstring that
    should be formatted
    into a single line.
    """


_FORMATTED_DOCSTRING = (
    "This is a multiline test docstring that should be formatted into a single line."
)


@pytest.mark.parametrize(
    ("option_cls", "kwargs"),
    [
        (SingleValueOption, {"name": "", "value_type": int}),
        (ListValueOption, {"name": "", "value_type": int}),
        (DictionaryValueOption, {"name": "", "value_type": int}),
        (ChoiceValueOption, {"name": "", "available_values": {"red", "green"}}),
        (
            ToggleableChoicesValueOption,
            {"name": "", "available_values": {"red", "green"}},
        ),
        (SingleValueOption, {"name": "opt", "value_type": list}),
        (ListValueOption, {"name": "opt", "value_type": list}),
        (DictionaryValueOption, {"name": "opt", "value_type": list}),
        (ChoiceValueOption, {"name": "opt", "available_values": set()}),
        (ToggleableChoicesValueOption, {"name": "opt", "available_values": set()}),
        (
            SingleValueOption,
            {"name": "opt", "value_type": int, "default_value": "invalid"},
        ),
        (
            ListValueOption,
            {"name": "opt", "value_type": int, "default_value": ["invalid"]},
        ),
        (
            DictionaryValueOption,
            {"name": "opt", "value_type": int, "default_value": {"k": "invalid"}},
        ),
        (
            ChoiceValueOption,
            {
                "name": "opt",
                "available_values": {"red", "green"},
                "default_value": "invalid",
            },
        ),
        (
            ToggleableChoicesValueOption,
            {
                "name": "opt",
                "available_values": {"choice1", "choice2"},
                "default_value": {"choice1": True, "invalid": False},
            },
        ),
    ],
)
def test_invalid_option_configuration_raises(option_cls, kwargs):
    with pytest.raises(OptionConfigurationError):
        option_cls(**kwargs)


def test_dictionary_option_accepts_heterogeneous_scalars_without_value_type():
    option = DictionaryValueOption(name="settings")

    option.validate_value({"name": "worker", "count": 2, "ratio": 0.5, "enabled": True})


@pytest.mark.parametrize("invalid_value", [[], {"nested": []}, None, object()])
def test_dictionary_option_rejects_non_scalars_without_value_type(invalid_value):
    option = DictionaryValueOption(name="settings")

    with pytest.raises(OptionValueValidationError):
        option.validate_value({"mode": invalid_value})


@pytest.mark.parametrize("value", [[{}], [[]]])
def test_list_option_rejects_unhashable_elements_when_duplicates_disallowed(value):
    option = ListValueOption(name="hosts", allow_duplicates=False)

    with pytest.raises(OptionValueValidationError):
        option.validate_value(value)


@pytest.mark.parametrize("value", [[], {}])
def test_choice_option_rejects_unhashable_values(value):
    option = ChoiceValueOption(name="format", available_values={"exe", "dll"})

    with pytest.raises(OptionValueValidationError):
        option.validate_value(value)


@pytest.mark.parametrize(
    ("option", "expected_json"),
    [
        (
            SingleValueOption(
                name="test_option",
                description="This is a test option",
                value_type=int,
                validating_regex=r"^\d+$",
                validating_function=_multiline_validator,
            ),
            {
                "name": "test_option",
                "description": "This is a test option",
                "required": True,
                "default_value": None,
                "value_type": "int",
                "minimum_length": None,
                "maximum_length": None,
                "less_than": None,
                "greater_than": None,
                "less_than_or_equal_to": None,
                "greater_than_or_equal_to": None,
                "validating_regex": r"^\d+$",
                "validating_function": _FORMATTED_DOCSTRING,
                "option_type": "SINGLE_VALUE_OPTION",
            },
        ),
        (
            ListValueOption(
                name="test_option",
                description="This is a test option",
                value_type=int,
                validating_regex=r"^\d+$",
                validating_function=_multiline_validator,
                allow_duplicates=False,
            ),
            {
                "name": "test_option",
                "description": "This is a test option",
                "required": True,
                "default_value": None,
                "allow_duplicates": False,
                "value_type": "int",
                "minimum_length": None,
                "maximum_length": None,
                "less_than": None,
                "greater_than": None,
                "less_than_or_equal_to": None,
                "greater_than_or_equal_to": None,
                "minimum_elements": None,
                "maximum_elements": None,
                "validating_regex": r"^\d+$",
                "validating_function": _FORMATTED_DOCSTRING,
                "option_type": "LIST_VALUE_OPTION",
            },
        ),
        (
            DictionaryValueOption(
                name="test_option",
                description="This is a test option",
                value_type=int,
                key_validating_regex=r"^[a-z]+$",
                key_validating_function=_multiline_validator,
                value_validating_regex=r"^\d+$",
                value_validating_function=_multiline_validator,
                validating_function=_multiline_validator,
            ),
            {
                "name": "test_option",
                "description": "This is a test option",
                "required": True,
                "default_value": None,
                "key_validating_regex": r"^[a-z]+$",
                "key_validating_function": _FORMATTED_DOCSTRING,
                "value_type": "int",
                "value_validating_regex": r"^\d+$",
                "value_validating_function": _FORMATTED_DOCSTRING,
                "validating_function": _FORMATTED_DOCSTRING,
                "option_type": "DICTIONARY_VALUE_OPTION",
            },
        ),
        (
            ChoiceValueOption(
                name="test_option",
                description="This is a test option",
                available_values={"red", "green", "blue"},
                default_value="red",
            ),
            {
                "name": "test_option",
                "description": "This is a test option",
                "required": True,
                "default_value": "red",
                "available_values": ["blue", "green", "red"],
                "option_type": "CHOICE_VALUE_OPTION",
            },
        ),
        (
            ToggleableChoicesValueOption(
                name="test_option",
                description="This is a test option",
                available_values={"choice1", "choice2", "choice3"},
                default_value={"choice1": True, "choice2": False, "choice3": True},
            ),
            {
                "name": "test_option",
                "description": "This is a test option",
                "required": True,
                "default_value": {
                    "choice1": True,
                    "choice2": False,
                    "choice3": True,
                },
                "available_values": ["choice1", "choice2", "choice3"],
                "option_type": "TOGGLEABLE_CHOICES_VALUE_OPTION",
            },
        ),
    ],
)
def test_option_to_json(option, expected_json):
    actual = option.to_json()
    if "available_values" in actual:
        actual["available_values"].sort()
    assert actual == expected_json


_PORT = SingleValueOption(
    name="port", value_type=int, greater_than=0, less_than_or_equal_to=65535
)
_EXCLUSIVE_RANGE = SingleValueOption(
    name="ratio", value_type=float, greater_than_or_equal_to=0.0, less_than=1.0
)
_HOSTNAME = SingleValueOption(
    name="hostname",
    value_type=str,
    minimum_length=3,
    maximum_length=8,
    validating_regex=r"^[a-z]+$",
    validating_function=_reject_forbidden,
)
_UNTYPED = SingleValueOption(name="anything")


@pytest.mark.parametrize(
    ("option", "value"),
    [
        (_PORT, 1),
        (_PORT, 65535),
        (_EXCLUSIVE_RANGE, 0.0),
        (_EXCLUSIVE_RANGE, 0.99),
        (_HOSTNAME, "abc"),
        (_HOSTNAME, "abcdefgh"),
        (_UNTYPED, "text"),
        (_UNTYPED, 3),
        (_UNTYPED, 2.5),
        (_UNTYPED, False),
    ],
)
def test_single_value_option_accepts_values_within_constraints(option, value):
    option.validate_value(value)


@pytest.mark.parametrize(
    ("option", "value"),
    [
        (_PORT, "80"),  # wrong type
        (_PORT, 0),  # greater_than is exclusive
        (_PORT, 65536),  # above less_than_or_equal_to
        (_EXCLUSIVE_RANGE, -0.1),  # below greater_than_or_equal_to
        (_EXCLUSIVE_RANGE, 1.0),  # less_than is exclusive
        (_HOSTNAME, "ab"),  # below minimum_length
        (_HOSTNAME, "abcdefghi"),  # above maximum_length
        (_HOSTNAME, "Abc"),  # fails validating_regex
        (_HOSTNAME, "forbid"),  # passes regex/length, fails function
        (_UNTYPED, [1]),  # untyped options still only take primitives
        (_UNTYPED, None),
    ],
)
def test_single_value_option_rejects_values_outside_constraints(option, value):
    with pytest.raises(OptionValueValidationError):
        option.validate_value(value)


_RATIO = SingleValueOption(name="ratio", value_type=float, default_value=1)
_RATIOS = ListValueOption(name="ratios", value_type=float)
_COUNT = SingleValueOption(name="count", value_type=int)
_COUNTS = ListValueOption(name="counts", value_type=int)
_RATIO_BY_NAME = DictionaryValueOption(name="by_name", value_type=float)
_COUNT_BY_NAME = DictionaryValueOption(name="by_name", value_type=int)


# JSON has one number type, in which 5 and 5.0 are the same, and booleans are no numbers.
@pytest.mark.parametrize(
    ("option", "value"), [(_RATIO, 5), (_RATIOS, [5, 0.5]), (_RATIO_BY_NAME, {"a": 5})]
)
def test_a_float_option_accepts_a_whole_number(option, value):
    option.validate_value(value)


@pytest.mark.parametrize(
    ("option", "value"),
    [
        (_RATIO, True),
        (_COUNT, True),
        (_COUNT, 5.0),
        (_COUNTS, [1, True]),
        (_COUNT_BY_NAME, {"a": True}),
        (ChoiceValueOption(name="level", available_values={1, 2}), True),
    ],
)
def test_a_number_option_rejects_a_boolean_or_a_fraction(option, value):
    with pytest.raises(OptionValueValidationError):
        option.validate_value(value)


# They cannot be written as JSON, and no comparison with NaN ever fails a range.
@pytest.mark.parametrize("value", [float("nan"), float("inf")])
def test_an_option_rejects_a_number_that_is_not_finite(value):
    for option, candidate in (
        (_RATIO, value),
        (_RATIOS, [value]),
        (_RATIO_BY_NAME, {"a": value}),
        (_UNTYPED, value),
    ):
        with pytest.raises(OptionValueValidationError):
            option.validate_value(candidate)


def _crashes(_value):
    raise RuntimeError("bug in validator")


def _rejects_with_detail(_value):
    raise OptionValueValidationSignal("no", detail={"why": "because"})


@pytest.mark.parametrize("function", [_crashes, _rejects_with_detail])
@pytest.mark.parametrize(
    ("option_cls", "parameter", "value"),
    [
        (SingleValueOption, "validating_function", "a"),
        (ListValueOption, "validating_function", ["a"]),
        (DictionaryValueOption, "key_validating_function", {"a": "b"}),
        (DictionaryValueOption, "value_validating_function", {"a": "b"}),
        (DictionaryValueOption, "validating_function", {"a": "b"}),
    ],
)
def test_every_option_reports_a_failing_validating_function(
    option_cls, parameter, value, function
):
    option = option_cls(name="opt", **{parameter: function})

    with pytest.raises(OptionValueValidationError) as error:
        option.validate_value(value)

    if function is _rejects_with_detail:
        assert error.value.detail == {"why": "because"}


_TAGS = ListValueOption(
    name="tags",
    value_type=str,
    allow_duplicates=False,
    minimum_elements=1,
    maximum_elements=3,
    maximum_length=5,
    validating_regex=r"^[a-z]+$",
    validating_function=_reject_forbidden,
)
_PORTS = ListValueOption(name="ports", value_type=int, greater_than=0, less_than=10)


@pytest.mark.parametrize(
    ("option", "value"),
    [
        (_TAGS, ["a"]),
        (_TAGS, ["a", "b", "c"]),
        (_PORTS, [1, 9]),
        (_PORTS, []),
        (ListValueOption(name="dupes", value_type=int), [1, 1]),
    ],
)
def test_list_value_option_accepts_valid_lists(option, value):
    option.validate_value(value)


@pytest.mark.parametrize(
    ("option", "value"),
    [
        (_TAGS, "a"),  # not a list
        (_TAGS, []),  # below minimum_elements
        (_TAGS, ["a", "b", "c", "d"]),  # above maximum_elements
        (_TAGS, ["a", "a"]),  # duplicates disallowed
        (_TAGS, ["a", 1]),  # element of the wrong type
        (_TAGS, ["toolong"]),  # element above maximum_length
        (_TAGS, ["A"]),  # element fails validating_regex
        (_TAGS, ["forb"]),  # element fails validating_function
        (_PORTS, [5, 10]),  # element outside the numeric range
        (_PORTS, [0]),
    ],
)
def test_list_value_option_rejects_invalid_lists(option, value):
    with pytest.raises(OptionValueValidationError):
        option.validate_value(value)


_TAGS_PREFIX = ListValueOption(
    name="tags", value_type=str, validating_function=_reject_forbidden
)


def test_list_value_option_runs_validating_function_on_every_element():
    _TAGS_PREFIX.validate_value(["ok", "fine"])
    with pytest.raises(OptionValueValidationError):
        _TAGS_PREFIX.validate_value(["ok", "forbid"])


def _reject_large_total(value):
    if sum(value.values()) > 10:
        raise OptionValueValidationSignal(message="total too large")


_LIMITS = DictionaryValueOption(
    name="limits",
    value_type=int,
    key_validating_regex=r"^[a-z]+$",
    key_validating_function=_reject_forbidden,
    value_validating_regex=r"^\d$",
    value_validating_function=lambda value: (
        None if value != 7 else _reject_forbidden("forbidden")
    ),
    validating_function=_reject_large_total,
)


def test_dictionary_value_option_accepts_a_valid_mapping():
    _LIMITS.validate_value({"cpu": 2, "memory": 3})
    _LIMITS.validate_value({})


@pytest.mark.parametrize(
    "value",
    [
        ["cpu", 2],  # not a dictionary
        {1: 2},  # non-string key
        {"CPU": 2},  # key fails key_validating_regex
        {"forbidden": 2},  # key fails key_validating_function
        {"cpu": "2"},  # value of the wrong type
        {"cpu": 12},  # value fails value_validating_regex
        {"cpu": 7},  # value fails value_validating_function
        {"cpu": 6, "memory": 5},  # whole mapping fails validating_function
    ],
)
def test_dictionary_value_option_rejects_an_invalid_mapping(value):
    with pytest.raises(OptionValueValidationError):
        _LIMITS.validate_value(value)


_FORMAT = ChoiceValueOption(name="format", available_values={"exe", "dll", 3})


@pytest.mark.parametrize("value", ["exe", "dll", 3])
def test_choice_value_option_accepts_an_available_value(value):
    _FORMAT.validate_value(value)


@pytest.mark.parametrize("value", ["EXE", "so", 4, None])
def test_choice_value_option_rejects_a_value_outside_the_choices(value):
    with pytest.raises(OptionValueValidationError):
        _FORMAT.validate_value(value)


_FEATURES = ToggleableChoicesValueOption(
    name="features", available_values={"logging", "tls"}
)


@pytest.mark.parametrize(
    "value",
    [{"logging": True, "tls": False}, {"tls": True}, {}],
)
def test_toggleable_choices_option_accepts_known_keys_mapped_to_booleans(value):
    _FEATURES.validate_value(value)


@pytest.mark.parametrize(
    "value",
    [
        ["logging"],  # not a dictionary
        {"unknown": True},  # key outside the available values
        {"logging": 1},  # truthy but not a boolean
        {"tls": "true"},
    ],
)
def test_toggleable_choices_option_rejects_invalid_mappings(value):
    with pytest.raises(OptionValueValidationError):
        _FEATURES.validate_value(value)


@pytest.mark.parametrize(
    "option",
    [
        ListValueOption(name="opt", value_type=str, default_value=["a"]),
        DictionaryValueOption(name="opt", value_type=str, default_value={"a": "b"}),
        ToggleableChoicesValueOption(
            name="opt", available_values={"a"}, default_value={"a": True}
        ),
    ],
    ids=["list", "dictionary", "toggleable-choices"],
)
def test_changing_a_serialized_option_does_not_change_the_option(option):
    option.to_json()["default_value"].clear()

    assert option.default_value
