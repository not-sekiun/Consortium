from consortium.api.models.option_models import ListValueOptionModel, Primitive
from consortium.client.ui.console import console
from consortium.client.ui.options.editors.base import (
    CANCELLED,
    Cancelled,
    Cell,
    PickerItem,
)
from consortium.client.ui.options.editors.collection import CollectionEditor
from consortium.client.ui.options.editors.scalar import ScalarEditor
from consortium.client.ui.options.editors.validation import check_value, value_rules
from consortium.client.ui.options.formatting import format_primitive, pluralize


class ListEditor(CollectionEditor[Primitive, list[Primitive] | None]):
    can_reorder = True

    def __init__(self, option: ListValueOptionModel, value: list[Primitive] | None):
        self._option = option
        self._value = value
        super().__init__(option=option, entries=list(value or []))

    # The second and later copies of an element.
    def _duplicate_indexes(self) -> set[int]:
        return {
            index
            for index, element in enumerate(self.entries)
            if element in self.entries[:index]
        }

    def create_items(self) -> list[PickerItem]:
        duplicates = self._duplicate_indexes()
        style = "ansibrightblack" if self._option.allow_duplicates else "ansired"
        return [
            PickerItem(
                value=element,
                label=format_primitive(element),
                cells=(Cell("duplicate" if index in duplicates else "", style),),
            )
            for index, element in enumerate(self.entries)
        ]

    def status(self) -> str:
        return pluralize(len(self.entries), "item", "items")

    def problem(self) -> str | None:
        count = len(self.entries)
        if self._value is None and not count:
            return None
        minimum, maximum = self._option.minimum_elements, self._option.maximum_elements
        if minimum is not None and count < minimum:
            return f"Needs at least {pluralize(minimum, 'item', 'items')}"
        if maximum is not None and count > maximum:
            return f"Takes at most {pluralize(maximum, 'item', 'items')}"
        if not self._option.allow_duplicates and self._duplicate_indexes():
            return "Duplicates are not allowed"
        # `set <option> <value>` takes elements that break the rules.
        rules = value_rules(self._option)
        for element in self.entries:
            try:
                check_value(rules=rules, value=element)
            except ValueError as exc:
                return f"{format_primitive(element)}: {exc}"
        return None

    def note(self) -> str:
        parts = []
        if self._option.minimum_elements is not None:
            minimum = pluralize(self._option.minimum_elements, "item", "items")
            parts.append(f"At least {minimum}")
        if self._option.maximum_elements is not None:
            maximum = pluralize(self._option.maximum_elements, "item", "items")
            parts.append(f"At most {maximum}")
        if not self._option.allow_duplicates:
            parts.append("No duplicates")
        return f" {console.symbols.separator} ".join(parts)

    async def ask_entry(self, index: int | None) -> Primitive | Cancelled:
        others = [
            element
            for position, element in enumerate(self.entries)
            if position != index
        ]
        element = await ScalarEditor(
            title=self.title,
            description=self.description,
            label="New item" if index is None else "Item",
            rules=value_rules(self._option),
            value=None if index is None else self.entries[index],
            taken=() if self._option.allow_duplicates else others,
        ).run()
        return CANCELLED if element is None else element

    # A list that was unset and stays empty is still unset.
    def result(self) -> list[Primitive] | None:
        return self.entries if self.entries or self._value is not None else None
