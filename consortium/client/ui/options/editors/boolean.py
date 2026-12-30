from prompt_toolkit.formatted_text import FormattedText
from prompt_toolkit.key_binding import KeyBindings, KeyPressEvent
from prompt_toolkit.layout import Window
from prompt_toolkit.layout.controls import FormattedTextControl

from consortium.api.models.option_models import SingleValueOptionModel
from consortium.client.ui.console import console
from consortium.client.ui.formatters import format_snake_case_to_title
from consortium.client.ui.options.editors.base import (
    Cancelled,
    Editor,
    Fragments,
    add_cancel_bindings,
    current_frame,
    join_lines,
    render_heading,
    render_hints,
    run_inline,
    wrap,
)
from consortium.client.ui.options.editors.validation import check_value, value_rules
from consortium.client.ui.options.formatting import format_primitive, option_type_label

_SELECTED_STYLE = "bold ansicyan"


# True and False side by side, with the selected one in brackets.
class BooleanEditor(Editor[bool]):
    def __init__(self, option: SingleValueOptionModel, value: bool | None):
        self._option = option
        self._selected = bool(option.default_value if value is None else value)

    # Why the selected value cannot be applied.
    def _problem(self) -> str | None:
        try:
            check_value(rules=value_rules(self._option), value=self._selected)
        except ValueError as exc:
            return str(exc)
        return None

    def _create_bindings(self) -> KeyBindings:
        bindings = KeyBindings()
        add_cancel_bindings(bindings)

        @bindings.add("left")
        @bindings.add("right")
        @bindings.add(" ")
        def toggle(event: KeyPressEvent) -> None:
            self._selected = not self._selected

        @bindings.add("t")
        @bindings.add("y")
        def select_true(event: KeyPressEvent) -> None:
            self._selected = True

        @bindings.add("f")
        @bindings.add("n")
        def select_false(event: KeyPressEvent) -> None:
            self._selected = False

        @bindings.add("enter", eager=True)
        @bindings.add("c-j", eager=True)
        def apply(event: KeyPressEvent) -> None:
            if self._problem() is None:
                event.app.exit(result=self._selected)

        return bindings

    def _render(self) -> FormattedText:
        frame = current_frame()
        choices: Fragments = [("", frame.indent)]
        for choice in (True, False):
            label = format_primitive(choice)
            if choice is self._selected:
                choices.append((_SELECTED_STYLE, f"[ {label} ]"))
            else:
                choices.append(("", f"  {label}  "))
        lines = render_heading(
            frame=frame,
            title=format_snake_case_to_title(self._option.name),
            status=option_type_label(self._option),
            description=self._option.description,
        )
        lines.append(choices)
        lines.append([])
        problem = self._problem()
        if problem is not None:
            lines.extend(
                [("ansired", frame.indent + line)]
                for line in wrap(problem, frame.inner)
            )
            lines.append([])
        lines.extend(
            render_hints(
                frame=frame,
                lines=[
                    [
                        (console.symbols.sideways, "Select"),
                        ("Space", "Toggle"),
                        ("Enter", "Apply"),
                        ("Esc", "Cancel"),
                    ]
                ],
            )
        )
        return join_lines(lines)

    async def run(self) -> bool | Cancelled:
        return await run_inline(
            container=Window(
                FormattedTextControl(self._render, focusable=True, show_cursor=False),
                dont_extend_height=True,
            ),
            bindings=self._create_bindings(),
        )
