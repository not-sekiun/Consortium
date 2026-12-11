from collections.abc import Callable
from typing import TYPE_CHECKING

from consortium.framework._core.framework_exceptions.plugins_framework_exceptions import (
    PluginsFrameworkError,
)
from consortium.framework.plugins.base_plugin import BasePlugin
from consortium.server.exceptions.service_exceptions.plugins_service_exceptions import (
    ConflictingPluginLabelError,
    DuplicatePluginLabelError,
    ExtensionDependencyNotFoundError,
    IncompatibleExtensionDependencyVersionError,
    IncompatiblePluginFrameworkVersionError,
    IncompatibleThirdPartyDependencyVersionError,
    InternalPluginError,
    InvalidPluginManifestFileJSONError,
    InvalidPluginManifestFileSchemaError,
    InvalidPluginPyProjectFileDependencyError,
    InvalidPluginPyProjectFileTOMLError,
    PluginAlreadyRegisteredError,
    PluginDependencyCycleError,
    PluginDependsOnInvalidExtensionDependencyError,
    PluginEntryPointModuleNotFoundError,
    PluginInterfaceError,
    PluginManifestFileNotFoundError,
    PluginNotFoundError,
    PluginSymbolNotFoundError,
    ThirdPartyDependencyNotFoundError,
)
from consortium.server.services.app_service import AppService
from consortium.server.services.extension_loader_services.extension_loader_service import (
    ExtensionLoaderService,
    ExtensionLoadingExceptions,
)
from consortium.server.services.paths_service import PathsService
from consortium.server.services.plugin_service_binding import bind_plugin_services
from consortium.server.services.plugin_store_service import PluginStoreService
from consortium.server.services.release_service import ReleaseService

if TYPE_CHECKING:
    from consortium.server.server_services import ExtensionServices


class PluginLoaderService(ExtensionLoaderService[BasePlugin]):
    _extension_type = BasePlugin
    _extension_framework_error = PluginsFrameworkError
    _extension_manifest_type = "plugin"
    # Raise plugin exceptions directly from the shared loader/registry pipeline instead
    # of raising generic extension exceptions and remapping them downstream.
    _extension_exceptions = ExtensionLoadingExceptions(
        manifest_file_not_found=PluginManifestFileNotFoundError,
        invalid_manifest_file_json=InvalidPluginManifestFileJSONError,
        invalid_manifest_file_schema=InvalidPluginManifestFileSchemaError,
        invalid_pyproject_file_toml=InvalidPluginPyProjectFileTOMLError,
        invalid_pyproject_file_dependency=InvalidPluginPyProjectFileDependencyError,
        third_party_dependency_not_found=ThirdPartyDependencyNotFoundError,
        incompatible_third_party_dependency_version=IncompatibleThirdPartyDependencyVersionError,
        entry_point_module_not_found=PluginEntryPointModuleNotFoundError,
        symbol_not_found=PluginSymbolNotFoundError,
        interface_error=PluginInterfaceError,
        internal_error=InternalPluginError,
        incompatible_framework_version=IncompatiblePluginFrameworkVersionError,
        extension_dependency_not_found=ExtensionDependencyNotFoundError,
        incompatible_extension_dependency_version=IncompatibleExtensionDependencyVersionError,
        depends_on_invalid_extension_dependency=PluginDependsOnInvalidExtensionDependencyError,
        dependency_cycle=PluginDependencyCycleError,
        conflicting_label=ConflictingPluginLabelError,
        not_found=PluginNotFoundError,
        already_registered=PluginAlreadyRegisteredError,
        duplicate_label=DuplicatePluginLabelError,
    )

    def __init__(
        self,
        app_service: AppService,
        plugin_store_service: PluginStoreService,
        release_service: ReleaseService,
        paths_service: PathsService,
        get_extension_services: Callable[[], ExtensionServices],
    ) -> None:
        super().__init__(
            release_service=release_service,
            paths_service=paths_service,
            get_extension_services=get_extension_services,
        )
        self._app_service = app_service
        self._plugin_store_service = plugin_store_service

    def _assemble_extension(self, extension_object: BasePlugin) -> BasePlugin:
        bind_plugin_services(
            plugin=extension_object,
            app_service=self._app_service,
            plugin_store_service=self._plugin_store_service,
        )
        return extension_object
