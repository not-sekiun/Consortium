import dataclasses
from collections.abc import Awaitable, Callable, Iterable, Mapping
from typing import Any

from pydantic import BaseModel, ConfigDict, ValidationError

from consortium.api.models.enums import EventType, State
from consortium.framework.plugins import BasePlugin

CONFIG_FILE_NAME = "config.json"
# The collection of the extension store with one entry for each kind. An entry maps the
# labels of the templates to the objects saved from them.
SAVED_COLLECTION = "saved"


class _ConfigModel(BaseModel):
    # An unknown key is a typo, which would otherwise go unnoticed.
    model_config = ConfigDict(extra="forbid")


class LabelConfigModel(_ConfigModel):
    # `None` uses the setting of the kind.
    persist: bool | None = None


class ListenerLabelConfigModel(LabelConfigModel):
    autostart: bool | None = None


class KindConfigModel(_ConfigModel):
    persist: bool = True
    # Overrides by the label of the listener or agent template.
    labels: Mapping[str, LabelConfigModel] = {}

    def persists(self, template_label: str) -> bool:
        override = self.labels.get(template_label)
        if override is None or override.persist is None:
            return self.persist
        return override.persist


class ListenersConfigModel(KindConfigModel):
    autostart: bool = True
    labels: Mapping[str, ListenerLabelConfigModel] = {}

    def autostarts(self, template_label: str) -> bool:
        override = self.labels.get(template_label)
        if override is None or override.autostart is None:
            return self.autostart
        return override.autostart


class PersistenceConfigModel(_ConfigModel):
    listeners: ListenersConfigModel = ListenersConfigModel()
    agent_generators: KindConfigModel = KindConfigModel()


@dataclasses.dataclass(frozen=True)
class _Kind:
    """One kind of object the plugin saves and restores."""

    # Names both the entry in the store and the section of the config.
    key: str
    noun: str
    template_noun: str
    profile_noun: str
    get_templates: Callable[[Any], Iterable[Any]]
    get_items: Callable[[Any], Iterable[Any]]
    template_label_of: Callable[[Any], str]
    to_entry: Callable[[Any], dict[str, Any]]
    # Creates the object from its saved values, and starts it if it needs to.
    restore_entry: Callable[[Plugin, Any, dict[str, Any]], Awaitable[None]]


async def _restore_listener(
    plugin: Plugin, listener_template: Any, entry: dict[str, Any]
) -> None:
    listeners_service = plugin.services.listeners
    listener = listeners_service.create(
        listener_template_id=str(listener_template.listener_template_id),
        parameters=entry["parameters"],
        name=entry["name"],
        description=entry["description"],
    )
    if not entry["previously_running"] or not plugin.config.listeners.autostarts(
        template_label=listener_template.label
    ):
        await plugin.event_logger.success(f"Created listener '{listener.name}'.")
        return
    try:
        await listeners_service.start(
            listener_id=str(listener.listener_id),
        )
    except Exception as exc:
        # The listener stays created, so it can be started by hand.
        await plugin.event_logger.error(
            f"Created listener '{listener.name}', but failed to start it. "
            f"{type(exc).__name__}: {exc}"
        )
        return
    await plugin.event_logger.success(
        f"Created and started listener '{listener.name}'."
    )


async def _restore_agent_generator(
    plugin: Plugin, agent_template: Any, entry: dict[str, Any]
) -> None:
    agent_generator = plugin.services.agent_generators.create(
        agent_template_id=str(agent_template.agent_template_id),
        parameters=entry["parameters"],
        name=entry["name"],
        description=entry["description"],
    )
    await plugin.event_logger.success(
        f"Created agent generator '{agent_generator.name}'."
    )


# Restored in this order: listeners first, then agent generators.
_KINDS = (
    _Kind(
        key="listeners",
        noun="listener",
        template_noun="listener template",
        profile_noun="listener profile",
        get_templates=lambda services: services.listener_templates.get_all(),
        get_items=lambda services: services.listeners.get_all(),
        template_label_of=lambda listener: listener.creating_listener_template.label,
        to_entry=lambda listener: {
            "previously_running": listener.status.state == State.RUNNING,
            "name": listener.name,
            "description": listener.description,
            "parameters": listener.parameters,
        },
        restore_entry=_restore_listener,
    ),
    _Kind(
        key="agent_generators",
        noun="agent generator",
        template_noun="agent template",
        profile_noun="agent profile",
        get_templates=lambda services: services.agent_templates.get_all(),
        get_items=lambda services: services.agent_generators.get_all(),
        template_label_of=lambda agent_generator: (
            agent_generator.creating_agent_template.label
        ),
        to_entry=lambda agent_generator: {
            "name": agent_generator.name,
            "description": agent_generator.description,
            "parameters": agent_generator.parameters,
        },
        restore_entry=_restore_agent_generator,
    ),
)


class Plugin(BasePlugin):
    label = "consortium.plugins.persistence_plugin"
    name = "Persistence Plugin"
    description = (
        "A plugin that saves the listeners and agent generators that exist when the "
        "server shuts down, and whether each listener is running. On the next startup "
        "it creates them again and starts the listeners that were running."
    )
    version = "0.1.0"
    compatible_framework_version = ">=0.1.0a1"
    authors = {"Sekiun (github.com/not-sekiun)"}
    # Everything is restored when the server starts and saved when it begins to stop,
    # through the server's events. The plugin runs so that it shows as running and can
    # be stopped: while it is not running, it neither restores nor saves.
    autostart = True

    async def on_setup(self) -> None:
        self.config = self._load_config()
        # Saving a kind replaces what was saved before, so it is done only once that kind
        # was restored at this server start. Otherwise a startup that fails or is
        # cancelled before or during the restore would replace what was saved with
        # nothing, or only part of it.
        self._restored_kinds: set[str] = set()
        events_service = self.services.events
        events_service.register_handler(
            event_type=EventType.SERVER_STARTED, event_handler=self._restore
        )
        # The server emits this before it stops anything, so whether each listener is
        # running is still known.
        events_service.register_handler(
            event_type=EventType.SERVER_STOPPING, event_handler=self._save
        )

    async def on_teardown(self) -> None:
        events_service = self.services.events
        events_service.deregister_handler(
            event_type=EventType.SERVER_STARTED, event_handler=self._restore
        )
        events_service.deregister_handler(
            event_type=EventType.SERVER_STOPPING, event_handler=self._save
        )

    async def on_running(self) -> None:
        # The work happens in the event handlers, so wait here until stopped.
        await self.stop_event.wait()

    def _is_running(self) -> bool:
        # Starting returns before the run loop begins, so the plugin can still be
        # STARTED when the server emits an event right after loading it.
        return self.status.state in (State.STARTED, State.RUNNING)

    def _load_config(self) -> PersistenceConfigModel:
        config_file = self.root_directory / CONFIG_FILE_NAME
        try:
            return PersistenceConfigModel.model_validate_json(
                config_file.read_text(encoding="utf-8")
            )
        except ValidationError as exc:
            raise ValueError(
                f"Invalid persistence plugin config at {config_file}: {exc}"
            ) from None

    async def _restore(self, event: object = None) -> None:
        if not self._is_running():
            await self.event_logger.info(
                "The plugin is not running, so nothing was restored."
            )
            return
        for kind in _KINDS:
            try:
                await self._restore_kind(kind=kind)
            except Exception as exc:
                await self.event_logger.error(
                    f"Failed to restore the saved {kind.noun}s, so they are kept as "
                    f"they are. {type(exc).__name__}: {exc}"
                )
                continue
            self._restored_kinds.add(kind.key)

    async def _restore_kind(self, kind: _Kind) -> None:
        saved = await self.services.extension_database.get(
            collection=SAVED_COLLECTION, key=kind.key, default={}
        )
        if not saved:
            return
        templates = {
            template.label: template for template in kind.get_templates(self.services)
        }
        config = getattr(self.config, kind.key)
        for template_label, entries in saved.items():
            if not config.persists(template_label=template_label):
                await self.event_logger.info(
                    f"Skipped {len(entries)} saved {kind.noun}(s) from "
                    f"{kind.template_noun} '{template_label}', because the config "
                    "excludes them."
                )
                continue
            template = templates.get(template_label)
            if template is None:
                await self.event_logger.warning(
                    f"No {kind.template_noun} has the label '{template_label}', so "
                    f"its {len(entries)} saved {kind.noun}(s) were skipped. The "
                    f"{kind.profile_noun} may have been relabelled or removed."
                )
                continue
            for entry in entries:
                try:
                    await kind.restore_entry(self, template, entry)
                except Exception as exc:
                    await self.event_logger.error(
                        f"Failed to restore a saved {kind.noun} from "
                        f"{kind.template_noun} '{template_label}'. "
                        f"{type(exc).__name__}: {exc}"
                    )

    async def _save(self, event: object = None) -> None:
        if not self._is_running():
            await self.event_logger.info(
                "The plugin is not running, so nothing is saved. What was saved before "
                "is kept."
            )
            return
        for kind in _KINDS:
            if kind.key not in self._restored_kinds:
                await self.event_logger.warning(
                    f"The saved {kind.noun}s were not restored at this server start, so "
                    "nothing is saved over them."
                )
                continue
            try:
                count = await self._save_kind(kind=kind)
            except Exception as exc:
                await self.event_logger.error(
                    f"Failed to save the {kind.noun}s. {type(exc).__name__}: {exc}"
                )
                continue
            await self.event_logger.success(f"Saved {count} {kind.noun}(s).")

    async def _save_kind(self, kind: _Kind) -> int:
        config = getattr(self.config, kind.key)
        saved: dict[str, list[dict[str, Any]]] = {}
        for item in kind.get_items(self.services):
            template_label = kind.template_label_of(item)
            if config.persists(template_label=template_label):
                saved.setdefault(template_label, []).append(kind.to_entry(item))
        await self.services.extension_database.put(
            collection=SAVED_COLLECTION, key=kind.key, value=saved
        )
        return sum(len(entries) for entries in saved.values())
