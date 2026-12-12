"""
Exception hierarchy:

- [`BaseServiceError`][consortium.server.exceptions.service_exceptions.base_service_exception.BaseServiceError]
    - [`ListenerProfilesServiceError`][consortium.server.exceptions.service_exceptions.listener_profiles_service_exceptions.ListenerProfilesServiceError]
        - [`ListenerProfileNotFoundError`][consortium.server.exceptions.service_exceptions.listener_profiles_service_exceptions.ListenerProfileNotFoundError]

The errors of loading a listener profile (an invalid manifest, a missing dependency, a
duplicate label, ...) are the generic errors of `extensions_service_exceptions`: one
extension loader serves every kind of extension. Only the not-found error is listener
profile specific.
"""

from consortium.server.exceptions.service_exceptions import (
    extensions_service_exceptions as ext_excs,
)
from consortium.server.exceptions.service_exceptions.base_service_exception import (
    BaseServiceError,
)


class ListenerProfilesServiceError(BaseServiceError):
    """Base exception for all errors that occur within the listener profiles service.

    Attributes:
        code: A stable machine-readable string identifying the specific error.
        message: A human-readable description of what went wrong and, where possible,
            how to resolve it.
        detail: Optional structured context about the error, or None when there is
            none.
    """

    code = "LISTENER_PROFILES_SERVICE_ERROR"


class ListenerProfileNotFoundError(
    ListenerProfilesServiceError,
    ext_excs.ExtensionNotFoundError,
):
    """Raised when the requested listener profile with the provided listener profile ID was not
    found in the listener profiles service.
    """

    code = "LISTENER_PROFILE_NOT_FOUND_ERROR"

    _EXTENSION_TYPE = "listener profile"
