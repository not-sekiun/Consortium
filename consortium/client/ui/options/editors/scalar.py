from collections.abc import Collection

from prompt_toolkit.buffer import Buffer
from prompt_toolkit.document import Document
from prompt_toolkit.formatted_text import FormattedText
from prompt_toolkit.key_binding import KeyBindings, KeyPressEvent
from prompt_toolkit.layout import HSplit, Window
from prompt_toolkit.layout.controls import BufferControl, FormattedTextControl
from prompt_toolkit.layout.dimension import Dimension

from consortium.api.models.option_models import Primitive
from consortium.client.ui.options.editors.base import (
    Cancelled,
    Editor,
    add_cancel_bindings,
    current_frame,
    fit,
    join_lines,
    render_heading,
    render_hints,
    render_rule,
    run_inline,
    single_line,
)
from consortium.client.ui.options.editors.validation import (
    ValueRules,
    check_value,
    describe_rules,
    parse_value,
)
from consortium.client.ui.options.formatting import (
    format_primitive,
    value_type_label,
)

# The most lines a long value takes up at once. The rest scroll.
_MAX_INPUT_ROWS = 5


# A line to type one value on, which starts as the current value. Enter does nothing
# until the text is a value the rules allow. `taken` holds values that may not be used
# again. Leaving the line empty when there was no value keeps it that way, and returns
# `None`.
class ScalarEditor(Editor[Primitive | None]):
    def __init__(
        self,
        title: str,
        description: str,
        label: str,
        rules: ValueRules,
        value: Primitive | None,
        taken: Collection[Primitive],
    ):
        self._title = title
        self._description = description
        self._label = label
        self._rules = rules
        self._value = value
        self._taken = taken
        # An option without a type takes any, so it keeps the one it has.
        self._value_type = rules.value_type or (
            "str" if value is None else type(value).__name__
        )
        self._buffer = Buffer(
            document=Document("" if value is None else str(value)), multiline=True
        )

    # Raises a `ValueError` that says what is wrong with the text.
    def _read(self) -> Primitive | None:
        text = self._buffer.text
        if self._value is None and not text:
            return None
        value = parse_value(text=text, value_type=self._value_type)
        check_value(rules=self._rules, value=value)
        if value in self._taken:
            raise ValueError(f"{format_primitive(value)} is already in use")
        return value

    def _create_bindings(self) -> KeyBindings:
        bindings = KeyBindings()
        add_cancel_bindings(bindings)

        @bindings.add("enter", eager=True)
        @bindings.add("c-j", eager=True)
        def apply(event: KeyPressEvent) -> None:
            try:
                value = self._read()
            except ValueError:
                # Already on screen, under the text.
                return
            event.app.exit(result=value)

        @bindings.add("c-u", eager=True)
        def clear(event: KeyPressEvent) -> None:
            self._buffer.reset()

        return bindings

    def _render_head(self) -> FormattedText:
        return join_lines(
            render_heading(
                frame=current_frame(),
                title=self._title,
                status=value_type_label(self._value_type),
                description=self._description,
            )
        )

    def _render_line_prefix(self, line_number: int, wrap_count: int) -> FormattedText:
        prefix = f"{current_frame().indent}{self._label}  "
        if line_number or wrap_count:
            return FormattedText([("", " " * len(prefix))])
        return FormattedText([("ansibrightblack", prefix)])

    def _render_foot(self) -> FormattedText:
        frame = current_frame()
        try:
            self._read()
            style, note = "ansibrightblack", describe_rules(self._rules)
        except ValueError as exc:
            style, note = "ansired", str(exc)
        lines = [] if frame.compact else [render_rule(frame)]
        # Kept when it is empty, so that the keys do not jump as an error comes and goes.
        lines.append([(style, frame.indent + fit(single_line(note), frame.inner))])
        lines.append([])
        lines.extend(
            render_hints(
                frame=frame,
                lines=[[("Enter", "Apply"), ("Ctrl+U", "Clear"), ("Esc", "Cancel")]],
            )
        )
        return join_lines(lines)

    async def run(self) -> Primitive | None | Cancelled:
        return await run_inline(
            container=HSplit(
                [
                    Window(
                        FormattedTextControl(self._render_head),
                        dont_extend_height=True,
                    ),
                    Window(
                        BufferControl(self._buffer),
                        height=Dimension(min=1, max=_MAX_INPUT_ROWS),
                        dont_extend_height=True,
                        wrap_lines=True,
                        get_line_prefix=self._render_line_prefix,
                    ),
                    Window(
                        FormattedTextControl(self._render_foot),
                        dont_extend_height=True,
                    ),
                ]
            ),
            bindings=self._create_bindings(),
        )
