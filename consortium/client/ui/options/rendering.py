import shlex
from typing import Any

from rich.table import Table
from rich.text import Text

from consortium.api.models.option_models import (
    ChoiceValueOptionModel,
    DictionaryValueOptionModel,
    ListValueOptionModel,
    OptionModel,
    SingleValueOptionModel,
    ToggleableChoicesValueOptionModel,
)
from consortium.client.models.template_models import TemplateInUse
from consortium.client.ui.console import console
from consortium.client.ui.formatters import format_snake_case_to_title
from consortium.client.ui.messages import print_info
from consortium.client.ui.options.formatting import (
    OptionStatus,
    enabled_choices,
    format_primitive,
    format_value,
    is_boolean,
    is_missing,
    is_modified,
    option_status,
    option_type_label,
    sort_choices,
    sorted_option_names,
)
from consortium.client.ui.tables import add_table_row

# Below this width the list leaves out its Type, Required and Status columns.
_NARROW_WIDTH = 76
# The same with descriptions, which need the room more than those columns do.
_NARROW_VERBOSE_WIDTH = 112
_STATUS_STYLES = {
    OptionStatus.MISSING: "bold red",
    OptionStatus.MODIFIED: "yellow",
    OptionStatus.DEFAULT: "bright_black",
    OptionStatus.OPTIONAL: "bright_black",
}
_STATUS_MARKS = {OptionStatus.MISSING: "!", OptionStatus.MODIFIED: "*"}


def _value_style(option: OptionModel, value: Any, status: OptionStatus) -> str:
    # Anything switched on is green, whether or not it differs from the default.
    if value is True or (
        isinstance(option, ToggleableChoicesValueOptionModel)
        and enabled_choices(value)
        and status is not OptionStatus.MISSING
    ):
        return "green"
    return _STATUS_STYLES[status]


def _is_listed(
    option: OptionModel,
    value: Any,
    only_modified: bool,
    only_missing: bool,
    search: str | None,
) -> bool:
    if (only_modified or only_missing) and not (
        (only_modified and is_modified(option, value))
        or (only_missing and is_missing(option, value))
    ):
        return False
    if search is None:
        return True
    query = search.casefold()
    return query in option.name.casefold() or query in option.description.casefold()


# With both `only_modified` and `only_missing`, lists the options that are either one.
def print_option_list(
    template: TemplateInUse,
    title: str,
    only_modified: bool,
    only_missing: bool,
    search: str | None,
    verbose: bool,
) -> None:
    names = [
        name
        for name in sorted_option_names(template)
        if _is_listed(
            option=template.options[name],
            value=template.option_values[name],
            only_modified=only_modified,
            only_missing=only_missing,
            search=search,
        )
    ]
    if template.options and not names:
        print_info("No options match")
        return

    narrow = console.width < (_NARROW_VERBOSE_WIDTH if verbose else _NARROW_WIDTH)
    marks = set()
    table = Table(title=title, highlight=True)
    table.add_column("Name", no_wrap=True)
    if not narrow:
        table.add_column("Type", no_wrap=True)
        table.add_column("Required", no_wrap=True)
    table.add_column("Value")
    if not narrow:
        table.add_column("Status", no_wrap=True)
    if verbose:
        table.add_column("Description")
    for name in names:
        option = template.options[name]
        value = template.option_values[name]
        status = option_status(option, value)
        marks.add(status)
        label = Text.assemble(
            (_STATUS_MARKS.get(status, " "), _STATUS_STYLES[status]),
            " ",
            (name, "cyan"),
        )
        cells: list[Any] = [label]
        if not narrow:
            cells.append(Text(option_type_label(option), style="bright_black"))
            cells.append(
                Text("Yes") if option.required else Text("No", style="bright_black")
            )
        # A value is highlighted by the table, as what it is rather than by its status.
        text = format_value(option, value)
        cells.append(
            Text(text, style=_STATUS_STYLES[status]) if value is None else text
        )
        if not narrow:
            cells.append(Text(status.value, style=_STATUS_STYLES[status]))
        if verbose:
            cells.append(option.description)
        add_table_row(table, *cells)

    # Counts every option, so that a filter does not hide that some are missing.
    separator = console.symbols.separator
    total = len(template.options)
    missing = sum(
        is_missing(option, template.option_values[name])
        for name, option in template.options.items()
    )
    caption = f"{total - missing} configured {separator} {missing} missing"
    if len(names) < total:
        caption = f"{len(names)} of {total} shown {separator} {caption}"
    table.caption = caption
    console.print(table)
    legend = []
    if OptionStatus.MISSING in marks:
        legend.append(
            Text("! Missing required", style=_STATUS_STYLES[OptionStatus.MISSING])
        )
    if OptionStatus.MODIFIED in marks:
        legend.append(Text("* Modified", style=_STATUS_STYLES[OptionStatus.MODIFIED]))
    if legend:
        console.print(Text("   ").join(legend))
    console.print(
        Text(
            f"set <name> to edit {separator} option info <name> for details",
            style="bright_black",
        ),
        "",
    )


def format_value_in_full(option: OptionModel, value: Any) -> str:
    if value is None:
        return format_value(option, value)
    match option:
        case ListValueOptionModel():
            if not value:
                return format_value(option, value)
            return ", ".join(format_primitive(element) for element in value)
        case DictionaryValueOptionModel():
            if not value:
                return format_value(option, value)
            return ", ".join(
                f"{key}={format_primitive(entry)}" for key, entry in value.items()
            )
        case SingleValueOptionModel() | ChoiceValueOptionModel():
            return format_primitive(value)
        case _:
            return format_value(option, value)


def _bound_rows(
    option: SingleValueOptionModel | ListValueOptionModel,
) -> list[tuple[str, str]]:
    prefix = "Element " if isinstance(option, ListValueOptionModel) else ""
    rows = []
    if option.greater_than_or_equal_to is not None:
        rows.append((f"{prefix}Minimum", str(option.greater_than_or_equal_to)))
    if option.greater_than is not None:
        rows.append((f"{prefix}Greater than", str(option.greater_than)))
    if option.less_than_or_equal_to is not None:
        rows.append((f"{prefix}Maximum", str(option.less_than_or_equal_to)))
    if option.less_than is not None:
        rows.append((f"{prefix}Less than", str(option.less_than)))
    if option.minimum_length is not None:
        rows.append((f"{prefix}Minimum length", str(option.minimum_length)))
    if option.maximum_length is not None:
        rows.append((f"{prefix}Maximum length", str(option.maximum_length)))
    if option.validating_regex is not None:
        rows.append((f"{prefix}Pattern", option.validating_regex))
    if option.validating_function:
        rows.append((f"{prefix}Validation", option.validating_function))
    return rows


def _constraint_rows(option: OptionModel) -> list[tuple[str, str]]:
    rows: list[tuple[str, str]] = []
    match option:
        case SingleValueOptionModel():
            rows.extend(_bound_rows(option))
        case ListValueOptionModel():
            if option.minimum_elements is not None:
                rows.append(("Minimum items", str(option.minimum_elements)))
            if option.maximum_elements is not None:
                rows.append(("Maximum items", str(option.maximum_elements)))
            rows.append(
                ("Duplicates", "Allowed" if option.allow_duplicates else "Not allowed")
            )
            if option.value_type is not None:
                rows.append(("Element type", option.value_type))
            rows.extend(_bound_rows(option))
        case DictionaryValueOptionModel():
            if option.key_validating_regex is not None:
                rows.append(("Key pattern", option.key_validating_regex))
            if option.key_validating_function:
                rows.append(("Key validation", option.key_validating_function))
            if option.value_type is not None:
                rows.append(("Value type", option.value_type))
            if option.value_validating_regex is not None:
                rows.append(("Value pattern", option.value_validating_regex))
            if option.value_validating_function:
                rows.append(("Value validation", option.value_validating_function))
            if option.validating_function:
                rows.append(("Validation", option.validating_function))
    return rows


def _choice_rows(option: OptionModel, value: Any) -> list[tuple[str, Text]]:
    symbols = console.symbols
    match option:
        case ChoiceValueOptionModel():
            lines = []
            for choice in sort_choices(option.available_values):
                tags = []
                if value is not None and choice == value:
                    tags.append("current")
                if option.default_value is not None and choice == option.default_value:
                    tags.append("default")
                marker = symbols.selected if "current" in tags else symbols.unselected
                line = Text.assemble(
                    (marker, "cyan" if "current" in tags else ""),
                    f" {format_primitive(choice)}",
                )
                if tags:
                    line.append(f"  {', '.join(tags)}", style="bright_black")
                lines.append(line)
            return [("Choices", Text("\n").join(lines))]
        case ToggleableChoicesValueOptionModel():
            enabled = enabled_choices(value)
            choices = sort_choices(option.available_values)
            on = [choice for choice in choices if choice in enabled]
            off = [choice for choice in choices if choice not in enabled]
            return [
                (
                    f"Enabled ({len(on)})",
                    Text(", ".join(on) or "None", style="green" if on else ""),
                ),
                (f"Disabled ({len(off)})", Text(", ".join(off) or "None")),
            ]
    return []


def _example_command(option: OptionModel, value: Any) -> str | None:
    name = option.name
    match option:
        case SingleValueOptionModel() if is_boolean(option):
            return f"set {name} {'false' if value is True else 'true'}"
        case SingleValueOptionModel() if option.value_type in ("int", "float"):
            example = option.greater_than_or_equal_to
            if example is None:
                example = option.default_value
            return None if example is None else f"set {name} {example}"
        case ChoiceValueOptionModel():
            others = [
                choice
                for choice in sort_choices(option.available_values)
                if choice != value
            ]
            return f"set {name} {shlex.quote(str(others[0]))}" if others else None
        case ToggleableChoicesValueOptionModel():
            choices = sort_choices(option.available_values)[:2]
            return f"set {name} {' '.join(shlex.quote(choice) for choice in choices)}"
    return None


def print_option_info(template: TemplateInUse, option_name: str) -> None:
    option = template.options[option_name]
    value = template.option_values[option_name]
    status = option_status(option, value)

    table = Table(
        title=Text.assemble(
            (format_snake_case_to_title(option.name), "bold cyan"),
            "   ",
            (option_type_label(option), "bright_black"),
        ),
        show_header=False,
    )
    table.add_column(style="bold", no_wrap=True)
    table.add_column()
    if option.description:
        add_table_row(table, "Description", option.description)
    add_table_row(table, "Required", "Yes" if option.required else "No")
    add_table_row(table, "Default", format_value_in_full(option, option.default_value))
    add_table_row(
        table,
        "Current",
        Text(
            format_value_in_full(option, value),
            style=_value_style(option, value, status),
        ),
    )
    add_table_row(table, "Status", Text(status.value, style=_STATUS_STYLES[status]))
    for label, text in _constraint_rows(option):
        add_table_row(table, label, text)
    for label, text in _choice_rows(option, value):
        add_table_row(table, label, text)
    add_table_row(table, "Edit", f"set {option.name}")
    add_table_row(table, "Reset", f"reset {option.name}")
    if not isinstance(option, ToggleableChoicesValueOptionModel):
        add_table_row(table, "Unset", f"unset {option.name}")
    example = _example_command(option, value)
    if example is not None:
        add_table_row(table, "Example", example)
    console.print(table, "")


# The model as the server sent it, for finding out why an option behaves as it does.
def print_raw_option_info(
    template: TemplateInUse, option_name: str, title: str
) -> None:
    option = template.options[option_name]
    value = template.option_values[option_name]
    table = Table(title=f"{title} Option Information", highlight=True, show_footer=True)
    table.add_column("Information", footer="[bold yellow]Current Value[/]")
    table.add_column("Data", footer=Text(str(value)) if value is not None else "")
    for key, field_value in option.model_dump(mode="json").items():
        add_table_row(table, format_snake_case_to_title(key), str(field_value))
    console.print(table, "")
