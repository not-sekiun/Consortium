import dataclasses
import json
import pathlib
from collections.abc import Awaitable, Callable, Iterable
from typing import Any

from consortium.api.models.enums import EventType, State
from consortium.framework.plugins import BasePlugin
from consortium.server.utils import atomic_write_bytes

PERSISTENCE_FILE_NAME = "persistence.json"


@dataclasses.dataclass(frozen=True)
class _Kind:
    """One kind of object the plugin saves and restores, as a section of the file."""

    key: str
    noun: str
    template_noun: str
    profile_noun: str
    entry_keys: frozenset[str]
    get_templates: Callable[[Any], Iterable[Any]]
    get_items: Callable[[Any], Iterable[Any]]
    template_label_of: Callable[[Any], object]
    to_entry: Callable[[Any], dict[str, Any]]
    # Creates the object from a checked entry, and starts it if it needs to.
    restore_entry: Callable[[Plugin, Any, dict[str, Any]], Awaitable[None]]


async def _restore_listener(
    plugin: Plugin, listener_template: Any, entry: dict[str, Any]
) -> None:
    # Checked before anything is created, so a bad entry leaves no listener behind.
    if not isinstance(entry["previously_running"], bool):
        raise ValueError("previously_running must be true or false")
    listeners_service = plugin.services.listeners_service
    listener = listeners_service.create_listener_from_listener_template_by_listener_template_id(
        listener_template_id=str(listener_template.listener_template_id),
        parameters=entry["parameters"],
        name=entry["name"],
        description=entry["description"],
    )
    if not entry["previously_running"]:
        plugin.event_logger.success(f"Created listener '{listener.name}'.")
        return
    try:
        await listeners_service.start_listener_by_listener_id(
            listener_id=str(listener.listener_id),
        )
    except Exception as exc:
        # The listener stays created, so it can be started by hand.
        plugin.event_logger.error(
            f"Created listener '{listener.name}', but failed to start it. "
            f"{type(exc).__name__}: {exc}"
        )
        return
    plugin.event_logger.success(f"Created and started listener '{listener.name}'.")


async def _restore_agent_generator(
    plugin: Plugin, agent_template: Any, entry: dict[str, Any]
) -> None:
    agent_generator = plugin.services.agent_generators_service.create_agent_generator_from_agent_template_by_agent_template_id(
        agent_template_id=str(agent_template.agent_template_id),
        parameters=entry["parameters"],
        name=entry["name"],
        description=entry["description"],
    )
    plugin.event_logger.success(f"Created agent generator '{agent_generator.name}'.")


# Restored in this order: listeners first, then agent generators.
_KINDS = (
    _Kind(
        key="listeners",
        noun="listener",
        template_noun="listener template",
        profile_noun="listener profile",
        entry_keys=frozenset(
            {"previously_running", "name", "description", "parameters"}
        ),
        get_templates=lambda services: (
            services.listener_templates_service.get_all_listener_templates()
        ),
        get_items=lambda services: services.listeners_service.get_all_listeners(),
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
        entry_keys=frozenset({"name", "description", "parameters"}),
        get_templates=lambda services: (
            services.agent_templates_service.get_all_agent_templates()
        ),
        get_items=lambda services: (
            services.agent_generators_service.get_all_agent_generators()
        ),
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

    @property
    def persistence_file(self) -> pathlib.Path:
        return self.root_directory / PERSISTENCE_FILE_NAME

    async def on_setup(self) -> None:
        # Saving replaces the file, so it is done only once a restore has finished at
        # this server start. Otherwise a startup that fails or is cancelled before or
        # during the restore, or a file that could not be read, would be overwritten
        # with nothing, or only part, of what was saved.
        self._restore_finished = False
        # The sections that could not be restored, written back as they were on save.
        self._kept_sections: dict[str, dict[str, list]] = {}
        events_service = self.services.events_service
        events_service.register_event_handler_to_event_type(
            event_type=EventType.START_SERVER, event_handler=self.restore
        )
        # The server emits this before it stops anything, so whether each listener is
        # running is still known.
        events_service.register_event_handler_to_event_type(
            event_type=EventType.STOP_SERVER, event_handler=self.save
        )

    async def on_teardown(self) -> None:
        events_service = self.services.events_service
        events_service.deregister_event_handler_from_event_type(
            event_type=EventType.START_SERVER, event_handler=self.restore
        )
        events_service.deregister_event_handler_from_event_type(
            event_type=EventType.STOP_SERVER, event_handler=self.save
        )

    async def on_running(self) -> None:
        # The work happens in the event handlers, so wait here until stopped.
        await self.stop_event.wait()

    def _is_running(self) -> bool:
        # Starting returns before the run loop begins, so the plugin can still be
        # STARTED when the server emits an event right after loading it.
        return self.status.state in (State.STARTED, State.RUNNING)

    async def restore(self, event: object = None) -> None:
        """Creates the saved listeners and agent generators again.

        Listeners that were running are started again. Every failure is logged rather
        than raised, so the server always starts.
        """
        if not self._is_running():
            self.event_logger.info(
                "The plugin is not running, so nothing was restored."
            )
            return
        try:
            saved = self._read_persistence_file()
        except Exception as exc:
            self.event_logger.error(
                f"Failed to read the persistence file {self.persistence_file}, so "
                "nothing was restored and the file is left as it is for you to fix. "
                f"{type(exc).__name__}: {exc}"
            )
            return
        kept_sections = {}
        for kind in _KINDS:
            section = saved.get(kind.key, {})
            if not await self._restore_section(kind, section):
                kept_sections[kind.key] = section
        self._kept_sections = kept_sections
        self._restore_finished = True

    async def save(self, event: object = None) -> None:
        """Writes every listener, whether it is running, and every agent generator.

        A failure is logged rather than raised, and leaves the file as it was.
        """
        if not self._is_running():
            self.event_logger.info(
                "The plugin is not running, so nothing is saved. The file keeps what "
                "was saved before."
            )
            return
        if not self._restore_finished:
            self.event_logger.warning(
                f"Nothing was restored from {self.persistence_file} at this server "
                "start, so nothing is saved over it."
            )
            return
        saved: dict[str, dict[str, list]] = {}
        try:
            for kind in _KINDS:
                if kind.key in self._kept_sections:
                    saved[kind.key] = self._kept_sections[kind.key]
                    continue
                section: dict[str, list] = {}
                for item in kind.get_items(self.services):
                    section.setdefault(str(kind.template_label_of(item)), []).append(
                        kind.to_entry(item)
                    )
                saved[kind.key] = section
            atomic_write_bytes(
                self.persistence_file, json.dumps(saved, indent=4).encode()
            )
        except Exception as exc:
            self.event_logger.error(
                f"Failed to save to {self.persistence_file}. "
                f"{type(exc).__name__}: {exc}"
            )
            return
        counts = ", ".join(
            f"{sum(map(len, saved[kind.key].values()))} {kind.noun}(s)"
            for kind in _KINDS
        )
        self.event_logger.success(f"Saved {counts} to {self.persistence_file}")

    async def _restore_section(self, kind: _Kind, section: dict[str, list]) -> bool:
        """Restores one section. Returns False if none of it could be restored."""
        if not section:
            return True
        try:
            templates = {
                template.label: template
                for template in kind.get_templates(self.services)
            }
        except Exception as exc:
            self.event_logger.error(
                f"Failed to get the {kind.template_noun}s, so no {kind.noun} was "
                f"restored and the saved {kind.noun}s are kept as they are. "
                f"{type(exc).__name__}: {exc}"
            )
            return False
        for template_label, entries in section.items():
            template = templates.get(template_label)
            if template is None:
                self.event_logger.warning(
                    f"No {kind.template_noun} has the label '{template_label}', so "
                    f"its {len(entries)} saved {kind.noun}(s) were skipped. The "
                    f"{kind.profile_noun} may have been relabelled or removed."
                )
                continue
            for entry in entries:
                try:
                    _check_entry(kind, entry)
                    await kind.restore_entry(self, template, entry)
                except Exception as exc:
                    self.event_logger.error(
                        f"Failed to restore a saved {kind.noun} from "
                        f"{kind.template_noun} '{template_label}'. "
                        f"{type(exc).__name__}: {exc}"
                    )
        return True

    def _read_persistence_file(self) -> dict[str, dict[str, list]]:
        if not self.persistence_file.exists():
            self.event_logger.info(
                f"No persistence file at {self.persistence_file}, so there is nothing "
                "to restore."
            )
            return {}
        content = self.persistence_file.read_text(encoding="utf-8").strip()
        if not content:
            self.event_logger.warning(
                "The persistence file is empty. Treating it as nothing saved."
            )
            return {}
        saved = json.loads(content)
        section_keys = [kind.key for kind in _KINDS]
        if not isinstance(saved, dict):
            raise ValueError(
                f"expected an object with the sections {', '.join(section_keys)}"
            )
        if unknown_keys := saved.keys() - set(section_keys):
            raise ValueError(
                f"unknown section(s) {', '.join(sorted(unknown_keys))}; expected "
                f"{', '.join(section_keys)}"
            )
        for kind in _KINDS:
            section = saved.get(kind.key, {})
            if not isinstance(section, dict) or not all(
                isinstance(entries, list) for entries in section.values()
            ):
                raise ValueError(
                    f"expected the {kind.key} section to map {kind.template_noun} "
                    "labels to lists"
                )
        return saved


def _check_entry(kind: _Kind, entry: object) -> None:
    # Checked before anything is created, so a bad entry leaves nothing behind.
    if not isinstance(entry, dict):
        raise ValueError(f"expected an object for each saved {kind.noun}")
    if missing_keys := kind.entry_keys - entry.keys():
        raise ValueError(
            f"the saved {kind.noun} has no {', '.join(sorted(missing_keys))}"
        )
