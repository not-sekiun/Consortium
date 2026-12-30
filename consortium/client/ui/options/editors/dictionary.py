from consortium.api.models.option_models import DictionaryValueOptionModel, Primitive
from consortium.client.ui.options.editors.base import (
    CANCELLED,
    Cancelled,
    Cell,
    PickerItem,
)
from consortium.client.ui.options.editors.collection import CollectionEditor
from consortium.client.ui.options.editors.scalar import ScalarEditor
from consortium.client.ui.options.editors.validation import (
    check_value,
    dictionary_key_rules,
    dictionary_value_rules,
)
from consortium.client.ui.options.formatting import format_primitive, pluralize


class DictionaryEditor(
    CollectionEditor[tuple[str, Primitive], dict[str, Primitive] | None]
):
    can_reorder = False

    def __init__(
        self, option: DictionaryValueOptionModel, value: dict[str, Primitive] | None
    ):
        self._option = option
        self._value = value
        super().__init__(option=option, entries=list((value or {}).items()))

    def create_items(self) -> list[PickerItem]:
        return [
            PickerItem(value=key, label=key, cells=(Cell(format_primitive(value)),))
            for key, value in self.entries
        ]

    def status(self) -> str:
        return pluralize(len(self.entries), "entry", "entries")

    # `set <option> <key> <value>` takes entries that break the rules.
    def problem(self) -> str | None:
        key_rules = dictionary_key_rules(self._option)
        entry_rules = dictionary_value_rules(self._option)
        for key, value in self.entries:
            try:
                check_value(rules=key_rules, value=key)
                check_value(rules=entry_rules, value=value)
            except ValueError as exc:
                return f"{format_primitive(key)}: {exc}"
        return None

    def note(self) -> str:
        if self._option.validating_function:
            return f"Server checks: {self._option.validating_function}"
        return ""

    # The key first, then its value, so that editing an entry can also rename it.
    async def ask_entry(self, index: int | None) -> tuple[str, Primitive] | Cancelled:
        rules = dictionary_value_rules(self._option)
        if index is None:
            old_key = None
            # Only text can be empty.
            old_value = "" if rules.value_type in (None, "str") else None
        else:
            old_key, old_value = self.entries[index]
        key = await ScalarEditor(
            title=self.title,
            description=self.description,
            label="New key" if index is None else "Key",
            rules=dictionary_key_rules(self._option),
            value=old_key,
            taken=[key for key, _ in self.entries if key != old_key],
        ).run()
        if key is None or key is CANCELLED:
            return CANCELLED
        value = await ScalarEditor(
            title=f"{self.title}: {key}",
            description=self.description,
            label="Value",
            rules=rules,
            value=old_value,
            taken=(),
        ).run()
        if value is None or value is CANCELLED:
            return CANCELLED
        return str(key), value

    # A dictionary that was unset and stays empty is still unset.
    def result(self) -> dict[str, Primitive] | None:
        return dict(self.entries) if self.entries or self._value is not None else None
