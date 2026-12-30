import asyncio
import contextlib
import io
from types import SimpleNamespace
from uuid import uuid4

import pytest
from prompt_toolkit.application import create_app_session
from prompt_toolkit.completion import CompleteEvent
from prompt_toolkit.data_structures import Size
from prompt_toolkit.document import Document
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput
from prompt_toolkit.output.vt100 import Vt100_Output

import consortium.client.ui.options.rendering as option_rendering_module
from consortium.api.models.enums import OptionType
from consortium.api.models.option_models import (
    ChoiceValueOptionModel,
    DictionaryValueOptionModel,
    ListValueOptionModel,
    SingleValueOptionModel,
    ToggleableChoicesValueOptionModel,
)
from consortium.client.commands.use_agent_template_interpreter_commands.agent_template_option import (
    AgentTemplateOptionCommand,
)
from consortium.client.commands.use_agent_template_interpreter_commands.agent_template_set_option import (
    AgentTemplateSetOptionCommand,
)
from consortium.client.models.template_models import TemplateInUse
from consortium.client.repl_interface.autocompletes import Autocomplete
from consortium.client.repl_interface.custom_completer import CustomCompleter
from consortium.client.ui.console import ClientConsole, console
from consortium.client.ui.options.browser import browse_options
from consortium.client.ui.options.changes import edit_value, undo_change
from consortium.client.ui.options.completion import (
    OptionValueCompleter,
    option_completions,
    option_toolbar_hint,
)
from consortium.client.ui.options.editors import create_editor
from consortium.client.ui.options.editors.base import CANCELLED
from consortium.client.ui.options.editors.choice import ChoiceEditor
from consortium.client.ui.options.editors.multi_choice import MultiChoiceEditor
from consortium.client.ui.options.feedback import print_change, print_unknown_option
from consortium.client.ui.options.formatting import (
    OptionStatus,
    format_difference,
    format_transition,
    format_value,
    option_status,
    option_type_label,
    sort_choices,
    values_equal,
)

pytestmark = pytest.mark.anyio

DOWN = "\x1b[B"
RIGHT = "\x1b[C"
SHIFT_UP = "\x1b[1;2A"
ENTER = "\r"
ESCAPE = "\x1b"
CTRL_A = "\x01"
CTRL_C = "\x03"
CTRL_E = "\x05"
CTRL_N = "\x0e"
CTRL_R = "\x12"
CTRL_U = "\x15"
CTRL_X = "\x18"
TAB = "\t"


# Types keys into whatever runs in the block, one group at a time, giving each editor
# the moment it needs to start before it is typed at. Used in the test body, not a
# fixture: prompt_toolkit keeps its input in a context variable.
@contextlib.asynccontextmanager
async def keyboard(output=None):
    with (
        create_pipe_input() as pipe_input,
        create_app_session(input=pipe_input, output=output or DummyOutput()),
    ):

        async def press(*groups: str) -> None:
            for group in groups:
                await asyncio.sleep(0.1)
                pipe_input.send_text(group)

        yield press


async def run_with_keys(editor, *groups: str):
    async with keyboard() as press:
        run = asyncio.create_task(editor.run())
        await press(*groups)
        return await asyncio.wait_for(run, 5)


def single_value(name: str, value_type: str, default, required: bool = False, **rules):
    option = SingleValueOptionModel(
        name=name,
        description=f"The {name}.",
        required=required,
        default_value=default,
        value_type=value_type,
        minimum_length=None,
        maximum_length=None,
        greater_than=None,
        less_than=None,
        greater_than_or_equal_to=None,
        less_than_or_equal_to=None,
        validating_regex=None,
        validating_function=None,
        option_type=OptionType.SINGLE_VALUE_OPTION,
    )
    return option.model_copy(update=rules)


def choice(name: str, values: list, default, required: bool = True):
    return ChoiceValueOptionModel(
        name=name,
        description=f"The {name}.",
        required=required,
        default_value=default,
        available_values=values,
        option_type=OptionType.CHOICE_VALUE_OPTION,
    )


def multi_choice(name: str, values: list[str], default: dict | None):
    return ToggleableChoicesValueOptionModel(
        name=name,
        description=f"The {name}.",
        required=False,
        default_value=default,
        available_values=values,
        option_type=OptionType.TOGGLEABLE_CHOICES_VALUE_OPTION,
    )


def list_option(name: str, default: list | None, **rules):
    option = ListValueOptionModel(
        name=name,
        description=f"The {name}.",
        required=False,
        default_value=default,
        allow_duplicates=True,
        value_type="str",
        minimum_length=None,
        maximum_length=None,
        greater_than=None,
        less_than=None,
        greater_than_or_equal_to=None,
        less_than_or_equal_to=None,
        minimum_elements=None,
        maximum_elements=None,
        validating_regex=None,
        validating_function=None,
        option_type=OptionType.LIST_VALUE_OPTION,
    )
    return option.model_copy(update=rules)


def dictionary(name: str, default: dict | None, **rules):
    option = DictionaryValueOptionModel(
        name=name,
        description=f"The {name}.",
        required=False,
        default_value=default,
        key_validating_regex=None,
        key_validating_function=None,
        value_type="str",
        value_validating_regex=None,
        value_validating_function=None,
        validating_function=None,
        option_type=OptionType.DICTIONARY_VALUE_OPTION,
    )
    return option.model_copy(update=rules)


COLUMNS = ["alpha", "beta", "delta", "gamma"]
FORMAT = choice("format", ["json", "csv", "text", "xml", "yaml"], "text")
COLUMN_OPTION = multi_choice("columns", COLUMNS, {"alpha": True})


def template(*options) -> TemplateInUse:
    return TemplateInUse(
        template_id=uuid4(),
        name="Example",
        options={option.name: option for option in options},
    )


def columns(*enabled: str) -> dict[str, bool]:
    return {column: column in enabled for column in COLUMNS}


@pytest.mark.parametrize(
    ("keys", "expected"),
    [
        ((ENTER,), columns("alpha", "gamma")),
        ((DOWN, " ", ENTER), columns("alpha", "beta", "gamma")),
        # Alphabetical, whatever order the template lists the choices in.
        ((" ", ENTER), columns("gamma")),
    ],
)
async def test_multi_choice_applies_the_whole_selection_on_enter(keys, expected):
    option = multi_choice("columns", list(reversed(COLUMNS)), None)
    editor = MultiChoiceEditor(option=option, value=columns("alpha", "gamma"))
    assert await run_with_keys(editor, *keys) == expected


async def test_multi_choice_bulk_keys_act_on_matches_and_keep_hidden_choices():
    editor = MultiChoiceEditor(option=COLUMN_OPTION, value=columns("alpha"))

    # `ta` matches beta and delta only.
    assert await run_with_keys(editor, "ta", CTRL_A, ENTER) == columns(
        "alpha", "beta", "delta"
    )

    editor = MultiChoiceEditor(option=COLUMN_OPTION, value=columns("alpha", "beta"))
    assert await run_with_keys(editor, "ta", CTRL_N, ENTER) == columns("alpha")

    editor = MultiChoiceEditor(option=COLUMN_OPTION, value=columns("alpha", "beta"))
    assert await run_with_keys(editor, "ta", TAB, ENTER) == columns("alpha", "delta")


async def test_multi_choice_restores_defaults_and_applies_with_nothing_shown():
    editor = MultiChoiceEditor(option=COLUMN_OPTION, value=columns("beta", "gamma"))
    # Nothing matches, yet the defaults come back and Enter still applies.
    assert await run_with_keys(editor, "zzz", CTRL_R, ENTER) == columns("alpha")


@pytest.mark.parametrize("key", [ESCAPE, CTRL_C])
@pytest.mark.parametrize(
    "editor_factory",
    [
        lambda: MultiChoiceEditor(option=COLUMN_OPTION, value=columns("alpha")),
        lambda: ChoiceEditor(option=FORMAT, value="json"),
        lambda: create_editor(single_value("verbose", "bool", True), True),
        lambda: create_editor(single_value("title", "str", None), "a"),
        lambda: create_editor(list_option("tags", None), ["a"]),
        lambda: create_editor(dictionary("metadata", None), {"a": "1"}),
    ],
)
async def test_editors_cancel_with_a_result_no_value_can_be_mistaken_for(
    key, editor_factory
):
    assert await run_with_keys(editor_factory(), " ", key) is CANCELLED


@pytest.mark.parametrize(
    ("keys", "expected"),
    [
        ((ENTER,), "json"),
        ((DOWN, ENTER), "text"),
        (("YA", ENTER), "yaml"),
        # Enter selects nothing until something matches.
        (("zzz", ENTER, "\x7f" * 3, "xml", ENTER), "xml"),
    ],
)
async def test_choice_starts_on_current_value_and_returns_the_choice(keys, expected):
    editor = ChoiceEditor(option=FORMAT, value="json")
    assert await run_with_keys(editor, *keys) == expected


async def test_choice_returns_typed_values_sorted_numerically():
    option = choice("retries", [10, 2, 33], 2)
    assert sort_choices(option.available_values) == [2, 10, 33]
    editor = ChoiceEditor(option=option, value=2)
    result = await run_with_keys(editor, DOWN, ENTER)
    assert result == 10
    assert isinstance(result, int)


async def test_choice_without_a_value_starts_on_the_default():
    editor = ChoiceEditor(option=FORMAT, value=None)
    assert await run_with_keys(editor, ENTER) == "text"


async def test_edit_value_applies_what_the_editor_returns_and_keeps_it_on_cancel():
    options = template(FORMAT, COLUMN_OPTION)
    async with keyboard() as press:
        # Sorted choices are csv, json, text (default), xml, yaml.
        run = asyncio.create_task(edit_value(options, "format"))
        await press(DOWN, ENTER)
        await asyncio.wait_for(run, 5)
        assert options.option_values["format"] == "xml"

        run = asyncio.create_task(edit_value(options, "format"))
        await press("yaml", ESCAPE)
        await asyncio.wait_for(run, 5)
        assert options.option_values["format"] == "xml"

        run = asyncio.create_task(edit_value(options, "columns"))
        await press("be", " ", ENTER)
        await asyncio.wait_for(run, 5)
        assert options.option_values["columns"] == columns("alpha", "beta")


@pytest.mark.parametrize(
    ("value", "keys", "expected"),
    [
        (True, (ENTER,), True),
        (True, (" ", ENTER), False),
        (False, (RIGHT, ENTER), True),
        (False, ("y", ENTER), True),
        (True, ("t", ENTER), True),
        (True, ("n", ENTER), False),
        (False, ("f", ENTER), False),
        # Without a value it starts on the default.
        (None, (ENTER,), True),
    ],
)
async def test_boolean_editor(value, keys, expected):
    editor = create_editor(option=single_value("verbose", "bool", True), value=value)
    assert await run_with_keys(editor, *keys) is expected


PORT = single_value(
    "port", "int", 80, greater_than_or_equal_to=1, less_than_or_equal_to=65535
)


@pytest.mark.parametrize(
    ("option", "value", "keys", "expected"),
    [
        (PORT, 80, ("80", ENTER), 8080),
        (PORT, 80, (CTRL_U, "443", ENTER), 443),
        # Enter is ignored for as long as the text is not a value the option takes.
        (PORT, 80, ("80000", ENTER, CTRL_U, "7", ENTER), 7),
        (PORT, 80, ("x", ENTER, CTRL_U, ENTER, "7", ENTER), 7),
        (single_value("ratio", "float", 1.5), 1.5, ("5", ENTER), 1.55),
        (
            single_value("ratio", "float", 1.5, greater_than=0, less_than=1),
            1.5,
            (ENTER, CTRL_U, "nan", ENTER, CTRL_U, "0", ENTER, ".5", ENTER),
            0.5,
        ),
        (
            single_value("title", "str", None, minimum_length=2, maximum_length=3),
            None,
            ("a", ENTER, "bcd", ENTER, "\x7f", ENTER),
            "abc",
        ),
        # The pattern has to match the start of the text only, as on the server.
        (
            single_value("title", "str", None, validating_regex="[a-z]"),
            None,
            ("1", ENTER, CTRL_U, "a1", ENTER),
            "a1",
        ),
        # Nothing typed leaves an option without a value alone, while text that was
        # there and is cleared becomes empty.
        (single_value("title", "str", None), None, (ENTER,), None),
        (single_value("title", "str", None), "a", (CTRL_U, ENTER), ""),
        # An option without a type keeps the type of its value.
        (single_value("any", None, None), 5, ("0", ENTER), 50),
        (single_value("any", None, None), None, ("50", ENTER), "50"),
    ],
)
async def test_scalar_editor_returns_only_values_the_option_takes(
    option, value, keys, expected
):
    result = await run_with_keys(create_editor(option=option, value=value), *keys)
    assert result == expected
    assert type(result) is type(expected)


@pytest.mark.parametrize(
    ("option", "value", "keys", "expected"),
    [
        (
            list_option("tags", None),
            ["a", "b"],
            (CTRL_N, "c", ENTER, SHIFT_UP, ENTER),
            ["a", "c", "b"],
        ),
        (
            list_option("tags", None),
            ["a", "b"],
            (CTRL_E, "z", ENTER, ENTER),
            ["az", "b"],
        ),
        (list_option("tags", None), ["a", "b"], (DOWN, CTRL_X, ENTER), ["a"]),
        # Leaving the text editor keeps the rest of the draft.
        (
            list_option("tags", None),
            ["a", "b"],
            (CTRL_X, CTRL_N, "c", ESCAPE, ENTER),
            ["b"],
        ),
        # A search decides which element is edited, and does not move any.
        (
            list_option("tags", None),
            ["red", "blue"],
            ("bl", SHIFT_UP, CTRL_E, "!", ENTER, ENTER),
            ["red", "blue!"],
        ),
        (list_option("tags", None), ["a"], (CTRL_N, "a", ENTER, ENTER), ["a", "a"]),
        (
            list_option("tags", None, allow_duplicates=False),
            ["a"],
            (CTRL_N, "a", ENTER, "b", ENTER, ENTER),
            ["a", "ab"],
        ),
        (
            list_option("ports", None, value_type="int", less_than=10),
            [1],
            (CTRL_N, "10", ENTER, "\x7f", ENTER, ENTER),
            [1, 1],
        ),
        # Enter waits until there are enough elements, and not too many.
        (
            list_option("tags", None, minimum_elements=1, maximum_elements=1),
            ["a"],
            (
                CTRL_X,
                ENTER,
                CTRL_N,
                "b",
                ENTER,
                CTRL_N,
                "c",
                ENTER,
                ENTER,
                CTRL_X,
                ENTER,
            ),
            ["b"],
        ),
        (list_option("tags", None, minimum_elements=1), None, (ENTER,), None),
    ],
)
async def test_list_editor_edits_a_draft_within_the_limits(
    option, value, keys, expected
):
    original = None if value is None else list(value)
    editor = create_editor(option=option, value=value)
    assert await run_with_keys(editor, *keys) == expected
    assert value == original


@pytest.mark.parametrize(
    ("option", "value", "keys", "expected"),
    [
        (
            dictionary("metadata", None),
            None,
            (CTRL_N, "a", ENTER, "1", ENTER, CTRL_N, "b", ENTER, ENTER, ENTER),
            {"a": "1", "b": ""},
        ),
        # Renames the key and keeps the value.
        (
            dictionary("metadata", None),
            {"a": "1", "b": "2"},
            (CTRL_E, "x", ENTER, ENTER, ENTER),
            {"ax": "1", "b": "2"},
        ),
        # A key that is in use is refused.
        (
            dictionary("metadata", None),
            {"a": "1"},
            (CTRL_N, "a", ENTER, "b", ENTER, "2", ENTER, ENTER),
            {"a": "1", "ab": "2"},
        ),
        (
            dictionary(
                "metadata",
                None,
                key_validating_regex="[a-z]",
                value_type="int",
                value_validating_regex="[1-9]",
            ),
            {},
            (
                *(CTRL_N, "1", ENTER, CTRL_U, "k", ENTER),
                *("0", ENTER, CTRL_U, "5", ENTER, ENTER),
            ),
            {"k": 5},
        ),
        (dictionary("metadata", None), {"a": "1"}, (CTRL_X, ENTER), {}),
        (dictionary("metadata", None), None, (ENTER,), None),
    ],
)
async def test_dictionary_editor_edits_a_draft_within_the_rules(
    option, value, keys, expected
):
    original = None if value is None else dict(value)
    editor = create_editor(option=option, value=value)
    assert await run_with_keys(editor, *keys) == expected
    assert value == original


async def test_browser_edits_in_place_and_remembers_search_and_focus():
    options = template(
        single_value("title", "str", None, required=True), FORMAT, COLUMN_OPTION
    )
    async with keyboard() as press:
        run = asyncio.create_task(browse_options(options))
        # Search for format, open its editor, pick the choice after text (xml), then
        # reopen on the remembered row and move once more to yaml.
        await press("form", ENTER, DOWN, ENTER)
        assert not run.done()
        await press(ENTER, DOWN, ENTER)
        await press(ESCAPE)
        await asyncio.wait_for(run, 5)
    # The browser came back on format with the search still typed: Enter reopened its
    # editor on the value the first edit left, and the second edit moved on from it.
    assert options.option_values["format"] == "yaml"
    assert options.option_values["title"] is None
    assert options.option_values["columns"] == {"alpha": True}


@pytest.mark.parametrize(
    "open_menu", [browse_options, lambda t: edit_value(t, "title")]
)
async def test_long_descriptions_are_shown_in_full(open_menu):
    words = [f"word{number}" for number in range(40)]
    options = template(single_value("title", "str", None, description=" ".join(words)))
    screen = io.StringIO()
    output = Vt100_Output(screen, lambda: Size(rows=30, columns=80), enable_cpr=False)
    async with keyboard(output) as press:
        run = asyncio.create_task(open_menu(options))
        await press(ESCAPE)
        await asyncio.wait_for(run, 5)
    assert [word for word in words if word not in screen.getvalue()] == []


async def test_browser_resets_and_unsets_and_refuses_to_unset_multi_choice(capsys):
    options = template(FORMAT, COLUMN_OPTION)
    options.option_values["format"] = "xml"
    options.option_values["columns"] = columns("beta")
    async with keyboard() as press:
        run = asyncio.create_task(browse_options(options))
        await press("format", CTRL_R, CTRL_X, ESCAPE)
        await asyncio.wait_for(run, 5)
        assert options.option_values["format"] is None

        run = asyncio.create_task(browse_options(options))
        await press("columns", CTRL_X, ESCAPE)
        await asyncio.wait_for(run, 5)
        assert options.option_values["columns"] == columns("beta")

        run = asyncio.create_task(browse_options(options))
        await press("columns", CTRL_R, ESCAPE)
        await asyncio.wait_for(run, 5)
        assert options.option_values["columns"] == {"alpha": True}
    assert "cannot be unset" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("option", "value", "expected"),
    [
        (single_value("verbose", "bool", False), False, "False"),
        (single_value("verbose", "bool", False), True, "True"),
        (single_value("title", "str", None), None, "<unset>"),
        (single_value("title", "str", None), "", '""'),
        (single_value("limit", "int", 5), 100, "100"),
        (choice("format", ["json"], None), "json", "json"),
        (COLUMN_OPTION, columns("alpha", "beta"), "2 of 4 enabled"),
        (COLUMN_OPTION, columns(), "0 of 4 enabled"),
        (list_option("tags", None), [], "Empty"),
        (list_option("tags", None), ["red"], "1 item {sep} red"),
        (
            list_option("tags", None),
            ["red", "blue", "green"],
            "3 items {sep} red, blue, green",
        ),
        (dictionary("metadata", None), {}, "Empty"),
        (dictionary("metadata", None), {"a": "1"}, "1 entry"),
        (dictionary("metadata", None), {"a": "1", "b": "2"}, "2 entries"),
    ],
)
def test_values_show_as_what_they_mean_not_as_python_objects(option, value, expected):
    assert format_value(option, value) == expected.format(sep=console.symbols.separator)


def test_long_strings_are_cut_with_an_ellipsis():
    shown = format_value(single_value("title", "str", None), "x" * 100)
    assert len(shown) < 100
    assert shown.endswith(console.symbols.ellipsis)


@pytest.mark.parametrize(
    ("option", "value", "expected"),
    [
        (single_value("title", "str", None, required=True), None, OptionStatus.MISSING),
        (single_value("title", "str", "a", required=True), "b", OptionStatus.MODIFIED),
        (single_value("title", "str", "a"), "a", OptionStatus.DEFAULT),
        (single_value("title", "str", None), None, OptionStatus.OPTIONAL),
    ],
)
def test_status_tells_missing_modified_default_and_optional(option, value, expected):
    assert option_status(option, value) is expected


@pytest.mark.parametrize(
    ("option", "label"),
    [
        (single_value("a", "str", None), "String"),
        (single_value("a", "int", None), "Integer"),
        (single_value("a", "float", None), "Float"),
        (single_value("a", "bool", None), "Boolean"),
        (FORMAT, "Choice"),
        (COLUMN_OPTION, "Multi-choice"),
        (list_option("a", None), "List"),
        (dictionary("a", None), "Dictionary"),
    ],
)
def test_option_types_have_plain_names(option, label):
    assert option_type_label(option) == label


def test_changes_to_collections_list_what_was_added_and_removed():
    assert format_difference(
        COLUMN_OPTION, columns("alpha", "beta"), columns("alpha", "gamma", "delta")
    ) == ["+ delta, gamma", "- beta"]
    assert format_difference(
        list_option("tags", None), ["red", "blue", "green"], ["red", "green", "purple"]
    ) == ["+ purple", "- blue"]
    assert format_difference(
        dictionary("metadata", None), {"a": "1", "b": "2"}, {"a": "9", "c": "3"}
    ) == ["+ c=3", "- b", f"~ a: 1 {console.symbols.arrow} 9"]
    assert format_difference(FORMAT, "json", "xml") == []


def test_transitions_summarize_counts_for_collections():
    arrow = console.symbols.arrow
    assert (
        format_transition(COLUMN_OPTION, columns("alpha", "beta"), columns("alpha"))
        == f"2/4 {arrow} 1/4 enabled"
    )
    assert (
        format_transition(list_option("tags", None), ["a", "b", "c"], ["a"])
        == f"3 {arrow} 1 item"
    )
    assert format_transition(FORMAT, "json", "xml") == f"json {arrow} xml"


def completions(completer, text: str):
    return list(completer.get_completions(Document(text), CompleteEvent()))


def test_multi_choice_values_complete_without_repeating_what_was_typed():
    completer = OptionValueCompleter(
        option=COLUMN_OPTION, value=columns("alpha", "gamma")
    )
    offered = {c.display_text: c.display_meta_text for c in completions(completer, "")}
    assert offered == {
        "alpha": "enabled",
        "beta": "disabled",
        "delta": "disabled",
        "gamma": "enabled",
    }
    typed = {c.display_text for c in completions(completer, " alpha be")}
    assert typed == {"beta"}
    assert "alpha" not in {c.display_text for c in completions(completer, "alpha ")}


def test_choice_values_complete_with_current_and_default_and_only_once():
    completer = OptionValueCompleter(option=FORMAT, value="json")
    offered = {c.display_text: c.display_meta_text for c in completions(completer, "")}
    assert offered["json"] == "current"
    assert offered["text"] == "default"
    assert offered["csv"] == ""
    assert completions(completer, "json ") == []


def test_values_with_spaces_are_quoted_when_completed():
    option = choice("mode", ["plain", "very fast"], "plain")
    [completion] = completions(OptionValueCompleter(option=option, value=None), "very")
    assert completion.text == "'very fast'"


async def test_option_names_complete_with_their_type_and_value():
    options = template(FORMAT, COLUMN_OPTION, single_value("limit", "int", 50))
    completer = CustomCompleter(
        completions=lambda: {"set": {Autocomplete.TEMPLATE_OPTION_WITH_VALUES: None}},
        resolver=lambda sentinel: _resolved(option_completions(options)),
    )
    found = [
        completion
        async for completion in completer.get_completions_async(
            Document("set co"), CompleteEvent()
        )
    ]
    assert [(c.text, c.display_meta_text) for c in found] == [
        ("columns", "Multi-choice  1 of 4 enabled")
    ]
    after_name = [
        completion.text
        async for completion in completer.get_completions_async(
            Document("set format "), CompleteEvent()
        )
    ]
    assert after_name == ["csv", "json", "text", "xml", "yaml"]


async def _resolved(value):
    return value


def test_toolbar_hints_an_option_once_its_name_is_typed():
    options = template(FORMAT, COLUMN_OPTION, single_value("limit", "int", 50))
    assert option_toolbar_hint(options, "set col") is None
    assert option_toolbar_hint(options, "set columns") is None
    assert option_toolbar_hint(options, "reset columns ") is None
    hint = option_toolbar_hint(options, "set columns ")
    assert "Multi-choice" in hint
    assert "4 available" in hint
    assert "Enter" in hint
    assert "Enter" not in option_toolbar_hint(options, "set columns alpha ")
    assert "Integer" in option_toolbar_hint(options, "set limit ")


def test_sparse_toggleable_default_is_equal_to_explicit_false_entries(capsys):
    explicit = columns("alpha")
    assert values_equal(COLUMN_OPTION, {"alpha": True}, explicit)
    assert not values_equal(COLUMN_OPTION, None, columns())
    assert option_status(COLUMN_OPTION, explicit) is OptionStatus.DEFAULT

    print_change(COLUMN_OPTION, {"alpha": True}, explicit)
    out = capsys.readouterr().out
    assert out.startswith("[*]")
    assert "'columns' is already" in out

    arrow = console.symbols.arrow
    print_change(FORMAT, "json", "xml", action="Set")
    assert capsys.readouterr().out == f"[+] Set 'format': json {arrow} xml\n"

    print_change(FORMAT, "xml", "text", action="Reset")
    assert (
        capsys.readouterr().out == f"[+] Reset 'format': xml {arrow} text (default)\n"
    )

    print_change(FORMAT, "text", None, action="Unset")
    assert capsys.readouterr().out == f"[+] Unset 'format': text {arrow} <unset>\n"


def test_print_unknown_option_suggests_close_match(capsys):
    print_unknown_option("agent template", "formt", ["format", "columns"])
    out = capsys.readouterr().out
    assert out.startswith("[-]")
    assert "formt" in out
    assert "Did you mean 'format'?" in out


@pytest.mark.parametrize("from_resource_file", [False, True])
async def test_interactive_set_refuses_without_a_terminal_or_from_resource_file(
    monkeypatch, from_resource_file, capsys
):
    options = template(FORMAT, COLUMN_OPTION)
    cmd = AgentTemplateSetOptionCommand()
    monkeypatch.setattr(
        "consortium.client.ui.prompts.sys.stdin.isatty",
        lambda: True,
    )
    monkeypatch.setattr(
        "consortium.client.ui.prompts.sys.stdout.isatty",
        lambda: False if not from_resource_file else True,
    )

    def make_context(args: list[str]):
        return SimpleNamespace(
            client_session=SimpleNamespace(rest_api=SimpleNamespace()),
            parsed_args=cmd.parse_arguments(args),
            repl_state=SimpleNamespace(run_from_resource_file=from_resource_file),
            agent_template=options,
        )

    await cmd.run(make_context([]))
    assert "interactive terminal" in capsys.readouterr().out
    assert options.option_values["format"] == "text"

    await cmd.run(make_context(["format"]))
    assert "interactive terminal" in capsys.readouterr().out
    assert options.option_values["format"] == "text"


async def test_option_list_orders_missing_first_and_adapts_to_narrow_width(
    monkeypatch,
):
    options = template(
        single_value("title", "str", None, required=True),
        single_value("description", "str", None, required=False),
        FORMAT,
        COLUMN_OPTION,
    )
    options.option_values["format"] = "yaml"
    cmd = AgentTemplateOptionCommand()

    wide = ClientConsole(
        emoji=False,
        width=120,
        force_terminal=False,
        no_color=True,
        color_system=None,
        record=True,
    )
    monkeypatch.setattr(option_rendering_module, "console", wide)
    await cmd.run(
        SimpleNamespace(
            client_session=SimpleNamespace(rest_api=SimpleNamespace()),
            parsed_args=cmd.parse_arguments(["list"]),
            agent_template=options,
        )
    )
    wide_out = wide.export_text()
    assert wide_out.index("title") < wide_out.index("columns")
    assert "Multi-choice" in wide_out
    assert "1 of 4 enabled" in wide_out
    assert "<unset>" in wide_out
    assert "3 configured" in wide_out
    assert "1 missing" in wide_out
    assert "! Missing required" in wide_out
    assert "* Modified" in wide_out

    narrow = ClientConsole(
        emoji=False,
        width=50,
        force_terminal=False,
        no_color=True,
        color_system=None,
        record=True,
    )
    monkeypatch.setattr(option_rendering_module, "console", narrow)
    await cmd.run(
        SimpleNamespace(
            client_session=SimpleNamespace(rest_api=SimpleNamespace()),
            parsed_args=cmd.parse_arguments(["list"]),
            agent_template=options,
        )
    )
    narrow_out = narrow.export_text()
    assert "title" in narrow_out
    assert "Type" not in narrow_out
    assert "Required" not in narrow_out
    assert "Status" not in narrow_out


@pytest.mark.parametrize(
    ("arguments", "listed"),
    [
        (["--modified"], {"format"}),
        (["--missing"], {"title"}),
        (["--modified", "--missing"], {"format", "title"}),
        # In the name of one and the description of another, whatever the case.
        (["--filter", "MAT"], {"format", "tags"}),
        (["--modified", "--filter", "title"], set()),
    ],
)
async def test_option_list_filters(arguments, listed, capsys):
    options = template(
        single_value("title", "str", None, required=True),
        list_option("tags", None, description="Matched against each host."),
        FORMAT,
        COLUMN_OPTION,
    )
    options.option_values["format"] = "yaml"
    cmd = AgentTemplateOptionCommand()
    await cmd.run(
        SimpleNamespace(
            parsed_args=cmd.parse_arguments(["list", *arguments]),
            agent_template=options,
        )
    )
    out = capsys.readouterr().out
    # The hint under the table has the word "name" but none of the option names.
    assert {name for name in options.options if f" {name} " in out} == listed
    assert "Matched against each host." not in out


async def test_option_list_tells_required_options_whether_or_not_they_have_a_value(
    monkeypatch,
):
    capture = ClientConsole(
        emoji=False, width=120, no_color=True, color_system=None, record=True
    )
    monkeypatch.setattr(option_rendering_module, "console", capture)
    options = template(
        single_value("host", "str", None, required=True),
        single_value("port", "int", 80, required=True),
        single_value("proxy", "str", None),
    )
    cmd = AgentTemplateOptionCommand()
    await cmd.run(
        SimpleNamespace(
            parsed_args=cmd.parse_arguments(["list"]), agent_template=options
        )
    )
    lines = capture.export_text().splitlines()
    rows = {
        name: next(line for line in lines if name in line) for name in options.options
    }
    assert "Yes" in rows["host"] and "Missing" in rows["host"]
    assert "Yes" in rows["port"] and "Default" in rows["port"]
    assert "No" in rows["proxy"] and "Yes" not in rows["proxy"]


async def test_option_list_shows_descriptions_when_verbose(monkeypatch):
    capture = ClientConsole(
        emoji=False, width=120, no_color=True, color_system=None, record=True
    )
    monkeypatch.setattr(option_rendering_module, "console", capture)
    cmd = AgentTemplateOptionCommand()
    await cmd.run(
        SimpleNamespace(
            parsed_args=cmd.parse_arguments(["list", "--verbose"]),
            agent_template=template(FORMAT),
        )
    )
    assert FORMAT.description in capture.export_text()


async def test_option_info_shows_constraints_and_supports_raw(monkeypatch):
    limit = SingleValueOptionModel(
        name="limit",
        description="Maximum number of results.",
        required=True,
        default_value=50,
        value_type="int",
        minimum_length=None,
        maximum_length=None,
        greater_than=None,
        less_than=None,
        greater_than_or_equal_to=1,
        less_than_or_equal_to=1000,
        validating_regex=None,
        validating_function=None,
        option_type=OptionType.SINGLE_VALUE_OPTION,
    )
    options = template(limit, COLUMN_OPTION)
    options.option_values["limit"] = 100
    cmd = AgentTemplateOptionCommand()
    capture = ClientConsole(
        emoji=False,
        width=120,
        force_terminal=False,
        no_color=True,
        color_system=None,
        record=True,
    )
    monkeypatch.setattr(option_rendering_module, "console", capture)

    await cmd.run(
        SimpleNamespace(
            client_session=SimpleNamespace(rest_api=SimpleNamespace()),
            parsed_args=cmd.parse_arguments(["info", "limit"]),
            agent_template=options,
        )
    )
    out = capture.export_text()
    assert "Minimum" in out and "1" in out
    assert "Maximum" in out and "1000" in out
    assert "Pattern" not in out
    assert "set limit 1" in out

    capture.clear()
    await cmd.run(
        SimpleNamespace(
            client_session=SimpleNamespace(rest_api=SimpleNamespace()),
            parsed_args=cmd.parse_arguments(["info", "columns"]),
            agent_template=options,
        )
    )
    col_out = capture.export_text()
    assert "Enabled (1)" in col_out
    assert "Disabled (3)" in col_out
    assert "Unset" not in col_out

    capture.clear()
    await cmd.run(
        SimpleNamespace(
            client_session=SimpleNamespace(rest_api=SimpleNamespace()),
            parsed_args=cmd.parse_arguments(["info", "limit", "--raw"]),
            agent_template=options,
        )
    )
    raw_out = capture.export_text()
    assert "Option Type" in raw_out
    assert "SINGLE_VALUE_OPTION" in raw_out


def set_context(options, arguments, from_resource_file=True):
    return SimpleNamespace(
        parsed_args=AgentTemplateSetOptionCommand().parse_arguments(arguments),
        repl_state=SimpleNamespace(run_from_resource_file=from_resource_file),
        agent_template=options,
    )


@pytest.mark.parametrize(
    ("option", "left", "right", "equal"),
    [
        (single_value("debug", "bool", False), False, 0, False),
        (single_value("port", "int", 1), 1, 1.0, False),
        (single_value("ratio", "float", 1), 1, 1.0, True),
        (single_value("ratio", "float", 1), 1.0, True, False),
        (list_option("ports", None, value_type="int"), [1, 2], [1, 2], True),
        (list_option("ports", None, value_type="int"), [1, 2], [True, 2], False),
        (dictionary("limits", None, value_type="int"), {"a": 1}, {"a": True}, False),
        (choice("mode", [1, True], 1), 1, True, False),
    ],
)
def test_values_of_another_type_are_not_equal(option, left, right, equal):
    assert values_equal(option, left, right) is equal


async def test_a_change_of_type_can_be_undone():
    options = template(single_value("debug", "bool", False))
    command = AgentTemplateSetOptionCommand()
    await command.run(set_context(options, ["debug", "0:int"]))
    assert options.option_values["debug"] is not False
    undo_change(options)
    assert options.option_values["debug"] is False


async def test_a_value_type_without_a_value_is_refused(monkeypatch, capsys):
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr("sys.stdout.isatty", lambda: True)
    options = template(single_value("any", None, None))
    context = set_context(options, ["any", "-t", "int"], from_resource_file=False)
    # Opening the editor would wait for keys until the timeout.
    async with keyboard():
        await asyncio.wait_for(AgentTemplateSetOptionCommand().run(context), 5)
    assert "--value-type" in capsys.readouterr().out
    assert options.option_values["any"] is None


async def test_pasted_search_is_used_without_its_line_break():
    options = template(
        single_value("alpha", "str", "a"), single_value("beta", "str", "b")
    )
    async with keyboard() as press:
        run = asyncio.create_task(browse_options(options))
        await press("\x1b[200~beta\n\x1b[201~", CTRL_X, ESCAPE)
        await asyncio.wait_for(run, 5)
    assert options.option_values == {"alpha": "a", "beta": None}


@pytest.mark.parametrize(
    ("option", "value", "keys", "expected"),
    [
        (
            single_value("verbose", "bool", True, validating_regex="^True$"),
            True,
            (" ", ENTER, " ", ENTER),
            True,
        ),
        # Entries that `set` took although they break the rules.
        (
            list_option("ports", None, value_type="int", less_than=10),
            [100, 3],
            (ENTER, CTRL_X, ENTER),
            [3],
        ),
        (
            list_option("ports", None, value_type="int"),
            ["a", 3],
            (ENTER, CTRL_X, ENTER),
            [3],
        ),
        (
            dictionary("metadata", None, key_validating_regex="[a-z]"),
            {"1": "x", "b": "y"},
            (ENTER, CTRL_X, ENTER),
            {"b": "y"},
        ),
    ],
)
async def test_editors_apply_nothing_that_breaks_the_rules(
    option, value, keys, expected
):
    assert await run_with_keys(create_editor(option=option, value=value), *keys) == (
        expected
    )


@pytest.mark.parametrize(
    ("rows", "description"), [(4, ""), (5, ""), (24, "word " * 400)]
)
async def test_the_focused_row_stays_visible_without_room_for_everything(
    rows, description
):
    screen = io.StringIO()
    output = Vt100_Output(screen, lambda: Size(rows=rows, columns=80), enable_cpr=False)
    editor = create_editor(
        option=choice("mode", ["first", "second"], "first").model_copy(
            update={"description": description}
        ),
        value="first",
    )
    async with keyboard(output) as press:
        run = asyncio.create_task(editor.run())
        await press(DOWN, ESCAPE)
        await asyncio.wait_for(run, 5)
    assert "second" in screen.getvalue()


def test_later_lines_of_a_value_do_not_pass_for_messages(capsys):
    print_change(single_value("title", "str", None), None, "ok\n[+] Changed")
    lines = capsys.readouterr().out.splitlines()
    assert [line.startswith("[+]") for line in lines] == [True, False]


async def test_options_without_known_values_complete_paths(tmp_path, monkeypatch):
    (tmp_path / "notes.txt").touch()
    monkeypatch.chdir(tmp_path)
    options = template(single_value("filename", "str", None), FORMAT)
    completer = CustomCompleter(
        completions=lambda: {"set": {Autocomplete.TEMPLATE_OPTION_WITH_VALUES: None}},
        resolver=lambda sentinel: _resolved(option_completions(options)),
    )

    async def complete(text: str) -> list[str]:
        event = CompleteEvent(completion_requested=True)
        return [
            completion.text
            async for completion in completer.get_completions_async(
                Document(text), event
            )
        ]

    assert await complete("set filename no") == ["notes.txt"]
    assert await complete("set format no") == []


def test_a_boolean_completes_only_once():
    completer = OptionValueCompleter(
        option=single_value("debug", "bool", False), value=False
    )
    assert [c.text for c in completions(completer, "")] == ["true", "false"]
    assert completions(completer, "true ") == []
