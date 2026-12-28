from abc import abstractmethod
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from consortium.framework.objects.release_objects import ReleaseFileModel


class ReleaseServiceProtocol(Protocol):
    """Gives access to the release of Consortium that is running."""

    @property
    @abstractmethod
    def release(self) -> ReleaseFileModel:
        """Loads and returns the release information from the release JSON file.

        The result is cached after the first access so the file is only read once.
        Because the property is cached, a failure here occurs on first access rather
        than at construction: a caller only sees it at the point the release
        information is first used.

        Returns:
            A parsed model containing the release metadata (e.g. version).

        Raises:
            ReleaseFileSystemError: If the release JSON file cannot be opened or read
                from disk.
            ReleaseFileEncodingError: If the release JSON file's content cannot be
                decoded as UTF-8 text.
            ReleaseFileJSONError: If the release JSON file does not contain valid
                JSON.
            ReleaseFileSchemaError: If the parsed JSON does not match the
                `ReleaseFileModel` schema.
        """
