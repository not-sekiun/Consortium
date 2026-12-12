"""
Exception hierarchy:

- [`BaseServiceError`][consortium.server.exceptions.service_exceptions.base_service_exception.BaseServiceError]
    - [`PluginsServiceError`][consortium.server.exceptions.service_exceptions.plugins_service_exceptions.PluginsServiceError]
        - [`PluginNotFoundError`][consortium.server.exceptions.service_exceptions.plugins_service_exceptions.PluginNotFoundError]
        - [`PluginUnloadingError`][consortium.server.exceptions.service_exceptions.plugins_service_exceptions.PluginUnloadingError]
            - [`PluginStopTimeoutError`][consortium.server.exceptions.service_exceptions.plugins_service_exceptions.PluginStopTimeoutError]
            - [`PluginTeardownError`][consortium.server.exceptions.service_exceptions.plugins_service_exceptions.PluginTeardownError]
            - [`PluginRequiresServerRestartError`][consortium.server.exceptions.service_exceptions.plugins_service_exceptions.PluginRequiresServerRestartError]

`PluginSetupError` is also a `PluginsServiceError` and an
[`ExtensionLoadingError`][consortium.server.exceptions.service_exceptions.extensions_service_exceptions.ExtensionLoadingError]:
a plugin that fails its setup has failed to load. It is not in the tree above because it
hangs under both bases.

The errors of loading a plugin (an invalid manifest, a missing dependency, a duplicate
label, ...) are the generic errors of `extensions_service_exceptions`: one extension
loader serves every kind of extension. Only the not-found error and the errors of
operating on a plugin (setup, stop, teardown) are plugin specific. The unloading errors
are raised directly by the plugin kind with a bespoke message, so they define their own
constructor.
"""

from pydantic import JsonValue

from consortium.server.exceptions.service_exceptions import (
    extensions_service_exceptions as ext_excs,
)
from consortium.server.exceptions.service_exceptions.base_service_exception import (
    BaseServiceError,
)


class PluginsServiceError(BaseServiceError):
    """Base exception for all errors that occur within the plugins service.

    Attributes:
        code: A stable machine-readable string identifying the specific error.
        message: A human-readable description of what went wrong and, where possible,
            how to resolve it.
        detail: Optional structured context about the error, or None when there is
            none.
    """

    code = "PLUGINS_SERVICE_ERROR"


class PluginNotFoundError(
    PluginsServiceError,
    ext_excs.ExtensionNotFoundError,
):
    """Raised when the requested plugin with the provided plugin ID was not found in the
    plugins service.
    """

    code = "PLUGIN_NOT_FOUND_ERROR"

    _EXTENSION_TYPE = "plugin"


class PluginUnloadingError(PluginsServiceError):
    """Base exception for all errors that occur during the unloading of a plugin."""

    code = "PLUGIN_UNLOADING_ERROR"


class PluginStopTimeoutError(PluginUnloadingError):
    """Raised when the plugin fails to stop within the specified timeout period during
    plugin unloading.
    """

    code = "PLUGIN_STOP_TIMEOUT_ERROR"

    def __init__(self, plugin_str: str):
        super().__init__(
            message=(
                f"Failed to unload plugin '{plugin_str}'. The plugin timed out while "
                f"attempting to stop it before unloading."
            ),
        )


class PluginRequiresServerRestartError(PluginUnloadingError):
    """Raised when unloading or reloading is attempted on a plugin that registered
    HTTP routes or mounts and therefore requires a full server restart.
    """

    code = "PLUGIN_REQUIRES_SERVER_RESTART_ERROR"

    def __init__(self, plugin_str: str):
        super().__init__(
            message=(
                f"Plugin {plugin_str} registered HTTP routes/mounts. A server restart "
                "is required to unload or reload it."
            )
        )


class PluginSetupError(PluginsServiceError, ext_excs.ExtensionLoadingError):
    """Raised when a plugin fails while running its `on_setup` hook during loading."""

    code = "PLUGIN_SETUP_ERROR"

    def __init__(
        self,
        plugin_str: str,
        error_message: str,
        detail: dict[str, JsonValue] | None = None,
    ):
        # Not `super().__init__`: next in the MRO is `ExtensionsServiceError.__init__`,
        # which builds its message from a template this class does not have, and would
        # leave the message empty and drop `detail`.
        BaseServiceError.__init__(
            self,
            message=(
                f"Failed to load plugin '{plugin_str}'. An error occurred "
                f"while the plugin was setting up: {error_message}"
            ),
            detail=detail,
        )


class PluginTeardownError(PluginUnloadingError):
    """Raised when a plugin fails while running its `on_teardown` hook during unloading."""

    code = "PLUGIN_TEARDOWN_ERROR"

    def __init__(
        self,
        plugin_str: str,
        error_message: str,
        detail: dict[str, JsonValue] | None = None,
    ):
        super().__init__(
            message=(
                f"Failed to unload plugin '{plugin_str}'. An error occurred "
                f"while the plugin was tearing down: {error_message}"
            ),
            detail=detail,
        )
