import pytest

from consortium.framework.framework_exceptions.base_framework_exception import (
    BaseFrameworkError,
)
from consortium.framework.options import (
    ChoiceValueOption,
    DictionaryValueOption,
    ListValueOption,
    SingleValueOption,
    ToggleableChoicesValueOption,
)
from consortium.server.grpc.generated import generator_provider_pb2 as pb2
from consortium.server.grpc.option_conversion import (
    option_from_message,
    option_value_to_message,
)


def _text(value: str) -> pb2.Primitive:
    return pb2.Primitive(string_value=value)


def _integer(value: int) -> pb2.Primitive:
    return pb2.Primitive(integer_value=value)


def _float(value: float) -> pb2.Primitive:
    return pb2.Primitive(float_value=value)


def _boolean(value: bool) -> pb2.Primitive:
    return pb2.Primitive(boolean_value=value)


COMMON = {"name": "option", "description": "What it is for.", "required": True}


@pytest.mark.parametrize(
    ("spec", "expected"),
    [
        (
            {
                "single_value": pb2.SingleValueOption(
                    default_value=_integer(443),
                    constraints=pb2.PrimitiveConstraints(
                        value_type=pb2.VALUE_TYPE_INTEGER,
                        greater_than=0,
                        less_than_or_equal_to=65535,
                    ),
                )
            },
            SingleValueOption(
                **COMMON,
                default_value=443,
                value_type=int,
                greater_than=0,
                less_than_or_equal_to=65535,
            ),
        ),
        (
            {
                "single_value": pb2.SingleValueOption(
                    constraints=pb2.PrimitiveConstraints(
                        value_type=pb2.VALUE_TYPE_STRING,
                        minimum_length=0,
                        maximum_length=8,
                        regex="^[a-z]*$",
                    )
                )
            },
            SingleValueOption(
                **COMMON,
                value_type=str,
                minimum_length=0,
                maximum_length=8,
                validating_regex="^[a-z]*$",
            ),
        ),
        ({"single_value": pb2.SingleValueOption()}, SingleValueOption(**COMMON)),
        # Defaults that are falsy, and must not be taken for no default.
        (
            {"single_value": pb2.SingleValueOption(default_value=_boolean(False))},
            SingleValueOption(**COMMON, default_value=False),
        ),
        (
            {"list_value": pb2.ListValueOption(default_value=pb2.PrimitiveList())},
            ListValueOption(**COMMON, default_value=[], allow_duplicates=False),
        ),
        (
            {
                "dictionary_value": pb2.DictionaryValueOption(
                    default_value=pb2.PrimitiveMap()
                )
            },
            DictionaryValueOption(**COMMON, default_value={}),
        ),
        (
            {
                "list_value": pb2.ListValueOption(
                    default_value=pb2.PrimitiveList(values=[_float(0.5), _float(1.5)]),
                    constraints=pb2.PrimitiveConstraints(
                        value_type=pb2.VALUE_TYPE_FLOAT,
                        greater_than_or_equal_to=0.5,
                        less_than=2,
                    ),
                    allow_duplicates=True,
                    minimum_elements=1,
                    maximum_elements=3,
                )
            },
            ListValueOption(
                **COMMON,
                default_value=[0.5, 1.5],
                allow_duplicates=True,
                value_type=float,
                greater_than_or_equal_to=0.5,
                less_than=2,
                minimum_elements=1,
                maximum_elements=3,
            ),
        ),
        (
            {
                "choice_value": pb2.ChoiceValueOption(
                    default_value=_text("x64"),
                    available_values=[_text("x64")],
                )
            },
            ChoiceValueOption(**COMMON, available_values={"x64"}, default_value="x64"),
        ),
        (
            {
                "toggleable_choices_value": pb2.ToggleableChoicesValueOption(
                    default_value={"strip": False}, available_values=["strip"]
                )
            },
            ToggleableChoicesValueOption(
                **COMMON, available_values={"strip"}, default_value={"strip": False}
            ),
        ),
        (
            {
                "toggleable_choices_value": pb2.ToggleableChoicesValueOption(
                    available_values=["strip"]
                )
            },
            ToggleableChoicesValueOption(**COMMON, available_values={"strip"}),
        ),
        (
            {
                "dictionary_value": pb2.DictionaryValueOption(
                    default_value=pb2.PrimitiveMap(values={"Accept": _text("html")}),
                    key_regex="^[A-Z]",
                    value_type=pb2.VALUE_TYPE_STRING,
                    value_regex="^[a-z]",
                )
            },
            DictionaryValueOption(
                **COMMON,
                default_value={"Accept": "html"},
                key_validating_regex="^[A-Z]",
                value_type=str,
                value_validating_regex="^[a-z]",
            ),
        ),
    ],
)
def test_an_option_is_the_same_as_one_declared_in_python(spec, expected):
    option = option_from_message(spec=pb2.OptionSpec(**COMMON, **spec))
    assert type(option) is type(expected)
    assert option.to_json() == expected.to_json()


@pytest.mark.parametrize(
    ("spec", "error"),
    [
        (pb2.OptionSpec(name="option"), ValueError),
        (
            pb2.OptionSpec(
                name="option",
                single_value=pb2.SingleValueOption(default_value=pb2.Primitive()),
            ),
            ValueError,
        ),
        (
            pb2.OptionSpec(
                name="option",
                dictionary_value=pb2.DictionaryValueOption(value_type=99),
            ),
            ValueError,
        ),
        (pb2.OptionSpec(single_value=pb2.SingleValueOption()), BaseFrameworkError),
        (
            pb2.OptionSpec(name="option", choice_value=pb2.ChoiceValueOption()),
            BaseFrameworkError,
        ),
        (
            pb2.OptionSpec(
                name="option",
                single_value=pb2.SingleValueOption(
                    default_value=_text("443"),
                    constraints=pb2.PrimitiveConstraints(
                        value_type=pb2.VALUE_TYPE_INTEGER
                    ),
                ),
            ),
            BaseFrameworkError,
        ),
    ],
    ids=[
        "no-type",
        "default-without-value",
        "unknown-value-type",
        "no-name",
        "no-choices",
        "default-of-wrong-type",
    ],
)
def test_a_bad_option_is_refused(spec, error):
    with pytest.raises(error):
        option_from_message(spec=spec)


@pytest.mark.parametrize(
    ("option", "value", "expected"),
    [
        (SingleValueOption(name="o"), "a", _text("a")),
        (SingleValueOption(name="o"), True, _boolean(True)),
        (SingleValueOption(name="o"), 5, _integer(5)),
        (SingleValueOption(name="o"), 5.0, _float(5)),
        # The provider would read 0 from the float field if 5 were sent as an integer.
        (SingleValueOption(name="o", value_type=float), 5, _float(5)),
        # More digits than a double has.
        (SingleValueOption(name="o", value_type=int), 2**53 + 1, _integer(2**53 + 1)),
        (ChoiceValueOption(name="o", available_values={1.5, 2.0}), 2, _float(2)),
        (ChoiceValueOption(name="o", available_values={"a", "b"}), "b", _text("b")),
    ],
)
def test_a_single_value_is_sent_as_the_type_of_its_option(option, value, expected):
    message = option_value_to_message(option=option, value=value)
    assert message == pb2.OptionValue(primitive=expected)


def test_collections_are_sent_as_the_types_of_their_options():
    assert option_value_to_message(
        option=ListValueOption(name="o", value_type=float), value=[1, 2.5]
    ) == pb2.OptionValue(list=pb2.PrimitiveList(values=[_float(1), _float(2.5)]))
    assert option_value_to_message(
        option=DictionaryValueOption(name="o"), value={"a": 1, "b": True}
    ) == pb2.OptionValue(
        map=pb2.PrimitiveMap(values={"a": _integer(1), "b": _boolean(True)})
    )
    assert option_value_to_message(
        option=ToggleableChoicesValueOption(name="o", available_values={"strip"}),
        value={"strip": False},
    ) == pb2.OptionValue(map=pb2.PrimitiveMap(values={"strip": _boolean(False)}))


def test_an_empty_list_is_not_sent_as_no_value():
    message = option_value_to_message(option=ListValueOption(name="o"), value=[])
    assert message.WhichOneof("value") == "list"


def test_an_integer_that_does_not_fit_is_an_error():
    with pytest.raises(ValueError):
        option_value_to_message(option=SingleValueOption(name="o"), value=2**63)
