import asyncio
import contextlib
from argparse import Namespace
from types import SimpleNamespace
from uuid import uuid4

import pytest
from prompt_toolkit.application import create_app_session
from prompt_toolkit.completion import CompleteEvent
from prompt_toolkit.document import Document
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput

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
from consortium.client.ui.options.changes import edit_value
from consortium.client.ui.options.completion import (
    OptionValueCompleter,
    option_completions,
    option_toolbar_hint,
)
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
ENTER = "\r"
ESCAPE = "\x1b"
CTRL_A = "\x01"
CTRL_C = "\x03"
CTRL_N = "\x0e"
CTRL_R = "\x12"
CTRL_X = "\x18"
TAB = "\t"


# Types keys into whatever runs in the block, one group at a time, giving each editor
# the moment it needs to start before it is typed at. Used in the test body, not a
# fixture: prompt_toolkit keeps its input in a context variable.
@contextlib.asynccontextmanager
async def keyboard():
    with (
        create_pipe_input() as pipe_input,
        create_app_session(input=pipe_input, output=DummyOutput()),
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


def single_value(name: str, value_type: str, default, required: bool = False):
    return SingleValueOptionModel(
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


def list_option(name: str, default: list | None):
    return ListValueOptionModel(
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


def dictionary(name: str, default: dict | None):
    return DictionaryValueOptionModel(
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


async def test_edit_value_leaves_a_type_without_an_editor_alone(capsys):
    options = template(single_value("limit", "int", 50))
    await edit_value(options, "limit")
    assert options.option_values["limit"] == 50
    assert "set limit <value>" in capsys.readouterr().out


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
    assert option_toolbar_hint(options, "set limit ") == "Integer"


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
            parsed_args=Namespace(sub_command="list"),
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
            parsed_args=Namespace(sub_command="list"),
            agent_template=options,
        )
    )
    narrow_out = narrow.export_text()
    assert "title" in narrow_out
    assert "Type" not in narrow_out
    assert "Status" not in narrow_out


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
