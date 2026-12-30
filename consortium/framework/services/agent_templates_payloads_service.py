import pathlib
import uuid
from abc import abstractmethod
from collections.abc import Collection, Sequence
from typing import TYPE_CHECKING, Any, BinaryIO, Literal, Protocol, TextIO

if TYPE_CHECKING:
    from consortium.api.models.repository_models import PayloadSort
    from consortium.framework.objects.repository_objects import PayloadProtocol


class AgentTemplatesPayloadsServiceProtocol(Protocol):
    """Manages payloads for the agent template that created the generator.

    Every payload it creates is attributed to that agent template. Reads, updates and
    deletes are not limited to it.
    """

    @abstractmethod
    def reserve_id(self) -> uuid.UUID:
        """Reserves the ID of a payload that is created later.

        For a caller that needs to know the ID before the payload exists, for example to
        build it into the payload. Give it as `payload_id` when creating the payload.

        Returns:
            The reserved payload ID.
        """

    @abstractmethod
    async def create_file(
        self,
        build_parameters: dict[str, Any],
        content: str | bytes | TextIO | BinaryIO,
        payload_data: dict[str, Any] | None = None,
        payload_id: str | uuid.UUID | None = None,
        name: str | None = None,
        description: str = "",
    ) -> PayloadProtocol:
        """Creates a file-based payload associated with the bound agent template.

        Forwards to `payloads.create_file`, injecting the agent template
        ID bound to this service so the caller does not need to supply it.

        Args:
            build_parameters: Parameters used to build the agent generator from the
                bound agent template (validated against the template).
            content: The file content to write to the repository, supplied either
                as an in-memory `str` or `bytes`, or as an open text or binary file
                object that is read to exhaustion.
            payload_data: Arbitrary metadata attached to the payload. When `None`, no
                extra metadata is stored.
            payload_id: A previously reserved ID to assign to this payload. When
                `None`, a new ID is generated automatically.
            name: A human-readable name for the payload file. When `None`, the
                resource UUID is used.
            description: An optional description for the payload.

        Returns:
            The created payload.

        Raises:
            AgentTemplateIDNotFoundError: If the bound agent template ID no longer
                exists.
            MissingRequiredAgentTemplateOptionError: If a required option is absent
                from `build_parameters`.
            AgentTemplateOptionNotFoundError: If `build_parameters` contains an unknown
                option name.
            AgentTemplateOptionValueValidationError: If an option value in
                `build_parameters` fails type or constraint validation.
            AgentTemplateValidatingFunctionError: If the agent template's validating
                function rejects the resolved options.
            ResourceIDReservationNotFoundError: If `payload_id` is provided but has no
                corresponding reservation.
            ResourceAlreadyExistsError: If an earlier attempt with `payload_id` failed
                and its content could not be removed from the repository.
            RepositoryResourceFileSystemError: If the file cannot be written to disk.
            RepositoryDatabaseError: If the metadata cannot be persisted to SQL.
            TypeError: If `payload_data` is not JSON serializable.
            UnicodeDecodeError: If `content` is a text stream carrying content that
                cannot be decoded.
        """

    @abstractmethod
    async def create_directory(
        self,
        build_parameters: dict[str, Any],
        content: bytes | BinaryIO,
        payload_data: dict[str, Any] | None = None,
        payload_id: str | uuid.UUID | None = None,
        archive_file_format: Literal["zip", "tar", "gztar", "bztar", "xztar"] = "zip",
        name: str | None = None,
        description: str = "",
    ) -> PayloadProtocol:
        """Creates a directory-based payload associated with the bound agent template.

        Forwards to `payloads.create_directory`, injecting the agent
        template ID bound to this service so the caller does not need to supply it.

        Args:
            build_parameters: Parameters used to build the agent generator from the
                bound agent template (validated against the template).
            content: The archive content to extract into the repository directory,
                supplied either as raw `bytes` or as an open binary file object that
                is read to exhaustion.
            payload_data: Arbitrary metadata attached to the payload. When `None`, no
                extra metadata is stored.
            payload_id: A previously reserved ID to assign to this payload. When
                `None`, a new ID is generated automatically.
            archive_file_format: The format of the archive to extract. Defaults to
                `"zip"`.
            name: A human-readable name for the payload directory. When `None`, the
                resource UUID is used.
            description: An optional description for the payload.

        Returns:
            The created payload.

        Raises:
            AgentTemplateIDNotFoundError: If the bound agent template ID no longer
                exists.
            MissingRequiredAgentTemplateOptionError: If a required option is absent
                from `build_parameters`.
            AgentTemplateOptionNotFoundError: If `build_parameters` contains an unknown
                option name.
            AgentTemplateOptionValueValidationError: If an option value in
                `build_parameters` fails type or constraint validation.
            AgentTemplateValidatingFunctionError: If the agent template's validating
                function rejects the resolved options.
            ResourceIDReservationNotFoundError: If `payload_id` is provided but has no
                corresponding reservation.
            ResourceAlreadyExistsError: If an earlier attempt with `payload_id` failed
                and its content could not be removed from the repository.
            InvalidRepositoryDirectoryArchiveFileFormatError: If `content` cannot be
                unpacked as `archive_file_format`.
            RepositoryResourceFileSystemError: If the directory cannot be created or the
                archive cannot be unpacked into it.
            RepositoryDatabaseError: If the metadata cannot be persisted to SQL.
            TypeError: If `payload_data` is not JSON serializable.
        """

    @abstractmethod
    async def add_file(
        self,
        build_parameters: dict[str, Any],
        path: pathlib.Path | str,
        payload_data: dict[str, Any] | None = None,
        payload_id: str | uuid.UUID | None = None,
        name: str | None = None,
        description: str = "",
        copy: bool = False,
    ) -> PayloadProtocol:
        """Registers an existing file on disk as a payload for the bound agent template.

        Forwards to `payloads.add_file`, injecting the agent template
        ID bound to this service so the caller does not need to supply it.

        Args:
            build_parameters: Parameters used to build the agent generator from the
                bound agent template (validated against the template).
            path: Path to the existing file to register.
            payload_data: Arbitrary metadata attached to the payload. When `None`,
                no extra metadata is stored.
            payload_id: A previously reserved ID to assign to this payload. When
                `None`, a new ID is generated.
            name: A human-readable name for the payload file. When `None`, the
                original filename is used.
            description: An optional description for the payload.
            copy: When `False` (default) the source file is moved into the repository.
                When `True` the source file is copied and the original is left in
                place.

        Returns:
            The registered payload.

        Raises:
            AgentTemplateIDNotFoundError: If the bound agent template ID no longer
                exists.
            MissingRequiredAgentTemplateOptionError: If a required option is absent
                from `build_parameters`.
            AgentTemplateOptionNotFoundError: If `build_parameters` contains an unknown
                option name.
            AgentTemplateOptionValueValidationError: If an option value in
                `build_parameters` fails type or constraint validation.
            AgentTemplateValidatingFunctionError: If the agent template's validating
                function rejects the resolved options.
            ResourceIDReservationNotFoundError: If `payload_id` is provided but has no
                corresponding reservation.
            ResourceAlreadyExistsError: If an earlier attempt with `payload_id` failed
                and its content could not be removed from the repository.
            RepositoryResourceFileSystemError: If no file exists at `path`, or the file
                cannot be moved or copied into the repository.
            RepositoryDatabaseError: If the metadata cannot be persisted to SQL.
            TypeError: If `payload_data` is not JSON serializable.
        """

    @abstractmethod
    async def add_directory(
        self,
        build_parameters: dict[str, Any],
        path: pathlib.Path | str,
        payload_data: dict[str, Any] | None = None,
        payload_id: str | uuid.UUID | None = None,
        name: str | None = None,
        description: str = "",
        copy: bool = False,
    ) -> PayloadProtocol:
        """Registers an existing directory on disk as a payload for the bound agent
        template.

        Forwards to `payloads.add_directory`, injecting the agent
        template ID bound to this service so the caller does not need to supply it.

        Args:
            build_parameters: Parameters used to build the agent generator from the
                bound agent template (validated against the template).
            path: Path to the existing directory to register.
            payload_data: Arbitrary metadata attached to the payload. When `None`,
                no extra metadata is stored.
            payload_id: A previously reserved ID to assign to this payload. When
                `None`, a new ID is generated.
            name: A human-readable name for the payload directory. When `None`, the
                original directory name is used.
            description: An optional description for the payload.
            copy: When `False` (default) the source directory is moved into the
                repository. When `True` the source directory is copied and the original
                is left in place.

        Returns:
            The registered payload.

        Raises:
            AgentTemplateIDNotFoundError: If the bound agent template ID no longer
                exists.
            MissingRequiredAgentTemplateOptionError: If a required option is absent
                from `build_parameters`.
            AgentTemplateOptionNotFoundError: If `build_parameters` contains an unknown
                option name.
            AgentTemplateOptionValueValidationError: If an option value in
                `build_parameters` fails type or constraint validation.
            AgentTemplateValidatingFunctionError: If the agent template's validating
                function rejects the resolved options.
            ResourceIDReservationNotFoundError: If `payload_id` is provided but has no
                corresponding reservation.
            ResourceAlreadyExistsError: If an earlier attempt with `payload_id` failed
                and its content could not be removed from the repository.
            RepositoryResourceFileSystemError: If no directory exists at `path`, or the
                directory or any file within it cannot be moved or copied into the
                repository.
            RepositoryDatabaseError: If the metadata cannot be persisted to SQL.
            TypeError: If `payload_data` is not JSON serializable.
        """

    @abstractmethod
    async def update(
        self,
        payload_id: str | uuid.UUID,
        name: str | None = None,
        description: str | None = None,
    ) -> PayloadProtocol:
        """Updates the name and description of a payload, whichever agent template it
        was built from.

        The agent template and build parameters recorded on the payload are not changed.
        To replace them, use `payloads.update`. A `PAYLOAD_UPDATED` event is emitted.

        Args:
            payload_id: The ID of the payload to update.
            name: A new human-readable name for the payload. When `None`, the existing
                name is preserved.
            description: A new description for the payload. When `None`, the existing
                description is preserved.

        Returns:
            The updated payload.

        Raises:
            ResourceNotFoundError: If no payload with the given ID exists.
            RepositoryDatabaseError: If the updated metadata cannot be persisted to SQL.
        """

    @abstractmethod
    async def delete(self, payload_id: str | uuid.UUID) -> None:
        """Deletes a payload by its ID, whichever agent template it was built from.

        Forwards to `payloads.delete`, which emits a
        `PAYLOAD_DELETED` event.

        Args:
            payload_id: The ID of the payload to delete.

        Raises:
            ResourceNotFoundError: If no payload with the given ID exists.
            RepositoryResourceFileSystemError: If the resource cannot be removed from
                disk.
            RepositoryDatabaseError: If the metadata cannot be deleted from SQL.
        """

    @abstractmethod
    def get(self, payload_id: str | uuid.UUID) -> PayloadProtocol:
        """Returns a payload by its ID, whichever agent template it was built from.

        Args:
            payload_id: The ID of the payload to retrieve.

        Returns:
            The requested payload.

        Raises:
            ResourceNotFoundError: If no payload with the given ID exists.
        """

    @abstractmethod
    def get_all(
        self,
        agent_type: str | None = None,
        ids: Collection[str | uuid.UUID] | None = None,
        id_prefix: str | None = None,
        search: str | None = None,
        sort: PayloadSort = "datetime_created",
        limit: int | None = None,
        offset: int | None = None,
    ) -> Sequence[PayloadProtocol]:
        """Returns the payloads that match every filter, sorted and then paged.

        Without arguments, every payload is returned, oldest first, whichever agent
        template each was built from.

        Args:
            agent_type: Only payloads of this agent type.
            ids: Only payloads with these IDs. An empty collection matches no payloads.
                IDs that no payload has, and values that are not valid UUIDs, are left
                out.
            id_prefix: Only payloads whose ID starts with this. Case and hyphens do not
                matter. A prefix that no UUID can have matches no payloads.
            search: Only payloads whose name or description contains this text, ignoring
                case. No character is a wildcard.
            sort: The field to sort by, or `-field` for descending. `name` ignores case.
                Payloads with the same value are ordered by ID.
            limit: The most payloads to return. When `None`, all matching payloads are
                returned.
            offset: How many matching payloads to skip, in the order of `sort`. Payloads
                created, deleted or renamed between two calls can shift a page.

        Returns:
            The matching payloads, both files and directories. Empty if none match.

        Raises:
            InvalidPageError: If `limit` is below 1 or `offset` is below 0.
        """
