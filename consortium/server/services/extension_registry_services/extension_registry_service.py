import pathlib
import uuid
from abc import ABC, abstractmethod

from consortium.framework._core.extensions import (
    ExtensionMetadata,
)
from consortium.server.exceptions.service_exceptions.extensions_service_exceptions import (
    ExtensionDependencyError,
    ExtensionLoadingError,
)
from consortium.server.services.extension_loader_services.extension_loader_service import (
    ExtensionLoaderService,
)
from consortium.server.utils import normalize_uuid


class ExtensionRegistryService[
    Extension: ExtensionMetadata,
    ExtensionLoadingErrorT: ExtensionLoadingError,
](ABC):
    _extension_loader_service: ExtensionLoaderService[Extension]

    def __init__(
        self,
        extension_loader_service: ExtensionLoaderService[Extension],
        extension_framework_directory: pathlib.Path,
    ) -> None:
        self._extension_loader_service = extension_loader_service
        self._extension_framework_directory = extension_framework_directory
        # The registry raises from the same exception set the loader carries, so a domain
        # surfaces its own registry errors (already registered, duplicate label, not found)
        # directly. Defaults to the generic extension exceptions.
        self._extension_exceptions = extension_loader_service._extension_exceptions
        self._extensions = {}

    # Each extension has a different attribute name for the extension ID. Provide an
    # override to get the extension ID regardless of what its named.
    # TODO: Consider maybe standardizing the extension ID attribute name across
    #  all extensions. If so, remove this method.
    @abstractmethod
    def _get_extension_id(self, extension: Extension) -> uuid.UUID: ...

    # Runs after the registration checks and before the extension is committed to the
    # registry, so an extension it raises for is never left registered.
    async def _extension_load_procedure(
        self,
        extension: Extension,
        context: dict,
    ) -> Extension:
        return extension

    # Runs before an extension is deregistered.
    async def _extension_unload_procedure(
        self,
        extension: Extension,
        context: dict,
    ) -> Extension:
        return extension

    def get_extension_from_directory(
        self,
        directory: pathlib.Path,
        ignore_enabled_extension_flag: bool = False,
    ) -> Extension | None:
        return self._extension_loader_service.get_extension_from_directory(
            directory=directory,
            ignore_enabled_extension_flag=ignore_enabled_extension_flag,
        )

    def find_extension_directories(
        self,
        directory: pathlib.Path,
    ) -> list[pathlib.Path]:
        return self._extension_loader_service.find_extension_directories(
            directory=directory,
        )

    def get_all_extensions_from_directory(
        self,
        directory: pathlib.Path,
        ignore_enabled_extension_flag: bool = False,
    ) -> tuple[
        list[Extension],
        list[pathlib.Path],
        list[tuple[pathlib.Path, ExtensionLoadingErrorT]] | None,
    ]:
        return self._extension_loader_service.get_all_extensions_from_directory(
            directory=directory,
            ignore_enabled_extension_flag=ignore_enabled_extension_flag,
        )

    def resolve_extension_load_order(
        self,
        extensions: list[Extension],
    ) -> tuple[
        list[Extension],
        list[tuple[Extension, ExtensionDependencyError]],
    ]:
        return self._extension_loader_service.resolve_extension_load_order(
            extensions=extensions,
            already_loaded_extensions=self.get_all_extensions(),
        )

    def _validate_registration(self, extension: Extension) -> None:
        extension_id = self._get_extension_id(extension=extension)
        if str(extension_id) in self._extensions:
            raise self._extension_exceptions.already_registered(
                extension_str=str(extension),
                extension_id=str(extension_id),
            )
        if extension.label and extension.label in [
            extension.label
            for extension in self._extensions.values()
            if extension.label
        ]:
            raise self._extension_exceptions.duplicate_label(
                extension_str=str(extension),
                label=extension.label,
            )
        self._extension_loader_service.validate_extension_extension_dependencies(
            extension=extension,
            registered_extensions=self.get_all_extensions(),
        )

    def register_extension(self, extension: Extension) -> None:
        self._validate_registration(extension=extension)
        self._extensions[str(self._get_extension_id(extension=extension))] = extension

    def register_extension_from_directory(
        self,
        directory: pathlib.Path,
        ignore_enabled_extension_flag: bool = False,
    ) -> Extension | None:
        extension = self.get_extension_from_directory(
            directory=directory,
            ignore_enabled_extension_flag=ignore_enabled_extension_flag,
        )
        # If `extension` is `None`, it implies a disabled extension was attempted to be
        # registered.
        if extension is None:
            return None

        self.register_extension(extension=extension)
        return extension

    async def load_extension(
        self,
        extension: Extension,
        context: dict | None = None,
    ) -> Extension:
        if context is None:
            context = {}
        self._validate_registration(extension=extension)
        extension = await self._extension_load_procedure(
            extension=extension,
            context=context,
        )
        self._extensions[str(self._get_extension_id(extension=extension))] = extension
        return extension

    async def load_extension_from_directory(
        self,
        directory: pathlib.Path,
        ignore_enabled_extension_flag: bool = False,
        context: dict | None = None,
    ) -> Extension | None:
        if context is None:
            context = {}
        extension = self.get_extension_from_directory(
            directory=directory,
            ignore_enabled_extension_flag=ignore_enabled_extension_flag,
        )
        if extension is None:
            return None
        return await self.load_extension(extension=extension, context=context)

    async def unload_extension_by_extension_id(
        self,
        extension_id: str | uuid.UUID,
        context: dict | None = None,
    ) -> Extension:
        if context is None:
            context = {}
        extension = self.get_extension_by_extension_id(extension_id=extension_id)
        await self._extension_unload_procedure(extension=extension, context=context)
        del self._extensions[str(self._get_extension_id(extension=extension))]
        return extension

    async def reload_extension_by_extension_id(
        self,
        extension_id: str | uuid.UUID,
        ignore_enabled_extension_flag: bool = False,
        load_context: dict | None = None,
        unload_context: dict | None = None,
    ) -> Extension | None:
        if load_context is None:
            load_context = {}
        if unload_context is None:
            unload_context = {}
        extension = self.get_extension_by_extension_id(extension_id=extension_id)
        extension_directory = extension.root_directory
        await self.unload_extension_by_extension_id(
            extension_id=extension_id,
            context=unload_context,
        )
        return await self.load_extension_from_directory(
            directory=extension_directory,
            ignore_enabled_extension_flag=ignore_enabled_extension_flag,
            context=load_context,
        )

    def get_extension_by_extension_id(self, extension_id: str | uuid.UUID) -> Extension:
        extension_id = normalize_uuid(extension_id)

        try:
            return self._extensions[extension_id]
        except KeyError:
            raise self._extension_exceptions.not_found(
                extension_id=extension_id
            ) from None

    def get_extensions_by_label(self, label: str) -> list[Extension]:
        return [
            extension
            for extension in self._extensions.values()
            if getattr(extension, "label", None) == label
        ]

    def get_all_extensions(self) -> list[Extension]:
        return list(self._extensions.values())
