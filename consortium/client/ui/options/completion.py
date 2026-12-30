from collections.abc import Iterable
from typing import Any

from prompt_toolkit.completion import CompleteEvent, Completion
from prompt_toolkit.document import Document

from consortium.api.models.option_models import (
    ChoiceValueOptionModel,
    OptionModel,
    ToggleableChoicesValueOptionModel,
)
from consortium.client.models.template_models import TemplateInUse
from consortium.client.repl_interface.autocompletes import DescribedCompleter
from consortium.client.repl_interface.lexer import TOKEN_WHITESPACE, scan_tokens
from consortium.client.ui.console import console
from consortium.client.ui.options.editors import has_editor
from consortium.client.ui.options.formatting import (
    enabled_choices,
    format_value,
    is_boolean,
    option_type_label,
    sort_choices,
)


def _quote(value: str) -> str:
    if any(
        character in TOKEN_WHITESPACE or character in "\\\"'" for character in value
    ):
        return "'" + value.replace("'", "'\\''") + "'"
    return value


# The values an option accepts, with what each one is at the moment, and without the
# ones already on the command line.
class OptionValueCompleter(DescribedCompleter):
    def __init__(self, option: OptionModel, value: Any):
        self._option = option
        self._value = value
        self.description = f"{option_type_label(option)}  {format_value(option, value)}"

    def _candidates(self) -> list[tuple[str, str]]:
        option = self._option
        if isinstance(option, ChoiceValueOptionModel):
            return [
                (
                    str(choice),
                    ", ".join(
                        tag
                        for tag, matches in (
                            ("current", choice == self._value),
                            ("default", choice == option.default_value),
                        )
                        if matches
                    ),
                )
                for choice in sort_choices(option.available_values)
            ]
        if isinstance(option, ToggleableChoicesValueOptionModel):
            enabled = enabled_choices(self._value)
            return [
                (choice, "enabled" if choice in enabled else "disabled")
                for choice in sort_choices(option.available_values)
            ]
        if is_boolean(option):
            return [("true", ""), ("false", "")]
        return []

    def get_completions(
        self, document: Document, complete_event: CompleteEvent
    ) -> Iterable[Completion]:
        text = document.text_before_cursor
        tokens = scan_tokens(text)
        typed = ""
        raw_typed = ""
        if tokens and tokens[-1].end == len(text):
            token = tokens.pop()
            typed, raw_typed = token.value, text[token.start : token.end]
        # A choice takes one value, so nothing follows it.
        if tokens and isinstance(self._option, ChoiceValueOptionModel):
            return
        supplied = {token.value for token in tokens}
        for candidate, meta in self._candidates():
            if candidate in supplied:
                continue
            if candidate.casefold().startswith(typed.casefold()):
                yield Completion(
                    text=_quote(candidate),
                    start_position=-len(raw_typed),
                    display=candidate,
                    display_meta=meta,
                )


def option_completions(template: TemplateInUse) -> dict[str, OptionValueCompleter]:
    return {
        name: OptionValueCompleter(option=option, value=template.option_values[name])
        for name, option in template.options.items()
    }


# What to tell about the option whose value the command being typed sets, or `None`
# when it is not that.
def option_toolbar_hint(template: TemplateInUse, text: str) -> str | None:
    tokens = scan_tokens(text)
    if len(tokens) < 2 or tokens[0].value != "set":
        return None
    option = template.options.get(tokens[1].value)
    # Still typing the name.
    if option is None or tokens[1].end == len(text):
        return None
    parts = [option_type_label(option)]
    if isinstance(option, ChoiceValueOptionModel | ToggleableChoicesValueOptionModel):
        parts.append(f"{len(option.available_values)} available")
    if len(tokens) == 2 and has_editor(option):
        parts.append("Enter to open selector")
    return f" {console.symbols.separator} ".join(parts)
