from abc import abstractmethod
from enum import Enum, auto

from prompt_toolkit.key_binding import KeyBindings, KeyPressEvent

from consortium.api.models.option_models import (
    DictionaryValueOptionModel,
    ListValueOptionModel,
)
from consortium.client.ui.console import console
from consortium.client.ui.formatters import format_snake_case_to_title
from consortium.client.ui.options.editors.base import (
    CANCELLED,
    Cancelled,
    Editor,
    Fragments,
    Hint,
    Picker,
    PickerItem,
)


class _Action(Enum):
    ADD = auto()
    EDIT = auto()
    APPLY = auto()


# Edits a draft of the entries of a list or a dictionary. Deleting and moving happen in
# the list itself, while adding and editing leave it for a moment to ask for the text.
# Nothing changes until Enter applies the whole draft.
class CollectionEditor[TEntry, TResult](Editor[TResult]):
    # Whether the order of the entries means anything.
    can_reorder: bool

    def __init__(
        self,
        option: ListValueOptionModel | DictionaryValueOptionModel,
        entries: list[TEntry],
    ):
        self.title = format_snake_case_to_title(option.name)
        self.description = option.description
        self.entries = entries

    @abstractmethod
    def create_items(self) -> list[PickerItem]:
        """One row for each entry, in the same order."""

    @abstractmethod
    def status(self) -> str:
        """Shown to the right of the title."""

    @abstractmethod
    def problem(self) -> str | None:
        """Why the draft cannot be applied as it is."""

    @abstractmethod
    def note(self) -> str:
        """What the draft has to satisfy, for when there is no problem."""

    @abstractmethod
    async def ask_entry(self, index: int | None) -> TEntry | Cancelled:
        """Ask for the entry at an index, or for a new one."""

    @abstractmethod
    def result(self) -> TResult:
        """The draft as a value of the option."""

    async def run(self) -> TResult | Cancelled:
        picker = _EntryPicker(editor=self)
        while True:
            action = await picker.run()
            match action:
                case Cancelled.CANCELLED:
                    return CANCELLED
                case _Action.APPLY:
                    return self.result()
                case _Action.ADD:
                    entry = await self.ask_entry(index=None)
                    if entry is not CANCELLED:
                        self.entries.append(entry)
                        # The search may not match what was added.
                        picker.query = ""
                        picker.focus = len(self.entries) - 1
                case _Action.EDIT:
                    entry = await self.ask_entry(index=picker.focus)
                    if entry is not CANCELLED:
                        self.entries[picker.focus] = entry
            picker.refresh()


class _EntryPicker(Picker[_Action]):
    def __init__(self, editor: CollectionEditor):
        self._editor = editor
        super().__init__(
            title=editor.title,
            description=editor.description,
            items=editor.create_items(),
            focus=0,
        )

    def refresh(self) -> None:
        self.items = self._editor.create_items()
        self._keep_focus_visible()

    def status(self) -> str:
        return self._editor.status()

    def row_prefix(self, item: PickerItem) -> str:
        return ""

    def empty_message(self) -> str:
        if self.items:
            return super().empty_message()
        return "Nothing here yet. Ctrl+N to add."

    def detail_lines(self, item: PickerItem | None) -> Fragments:
        problem = self._editor.problem()
        if problem is not None:
            return [("ansired", problem)]
        note = self._editor.note()
        return [("ansibrightblack", note)] if note else []

    def hints(self) -> list[list[Hint]]:
        entry_keys = [("Ctrl+N", "Add"), ("Ctrl+E", "Edit"), ("Ctrl+X", "Delete")]
        # Entries that a search hides would make a move look like it did nothing.
        if self._editor.can_reorder and not self.query:
            entry_keys.append((f"Shift+{console.symbols.navigate}", "Move"))
        return [
            [(console.symbols.navigate, "Navigate"), ("Type", "Search")],
            entry_keys,
            [("Enter", "Apply"), ("Esc", "Cancel")],
        ]

    # The whole draft is applied, whatever the search shows.
    def can_accept(self, item: PickerItem | None) -> bool:
        return self._editor.problem() is None

    def accept(self, item: PickerItem | None) -> _Action:
        return _Action.APPLY

    def _move_entry(self, step: int) -> None:
        target = self.focus + step
        if (
            self._editor.can_reorder
            and not self.query
            and 0 <= target < len(self._editor.entries)
        ):
            entries = self._editor.entries
            entries.insert(target, entries.pop(self.focus))
            self.focus = target
            self.refresh()

    def add_bindings(self, bindings: KeyBindings) -> None:
        @bindings.add("c-n")
        @bindings.add("insert")
        def add(event: KeyPressEvent) -> None:
            event.app.exit(result=_Action.ADD)

        @bindings.add("c-e")
        @bindings.add("f2")
        def edit(event: KeyPressEvent) -> None:
            if self.focused_item() is not None:
                event.app.exit(result=_Action.EDIT)

        @bindings.add("c-x")
        @bindings.add("delete")
        def delete(event: KeyPressEvent) -> None:
            if self.focused_item() is not None:
                del self._editor.entries[self.focus]
                self.focus = max(0, min(self.focus, len(self._editor.entries) - 1))
                self.refresh()

        @bindings.add("s-up")
        @bindings.add("c-up")
        def move_up(event: KeyPressEvent) -> None:
            self._move_entry(-1)

        @bindings.add("s-down")
        @bindings.add("c-down")
        def move_down(event: KeyPressEvent) -> None:
            self._move_entry(1)
