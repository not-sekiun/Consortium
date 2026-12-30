import pathlib
import uuid
from abc import abstractmethod
from collections.abc import Collection, Sequence
from typing import TYPE_CHECKING, Any, BinaryIO, Literal, Protocol, TextIO

if TYPE_CHECKING:
    from consortium.api.models.repository_models import PayloadSort
    from consortium.framework.objects.repository_objects import PayloadProtocol


class PayloadsServiceProtocol(Protocol):
    """Manages the payloads that agent generators build.

    Attributes:
        repository_directory_path: The directory the payloads are stored in.
    """

    repository_directory_path: pathlib.Path

    @abstractmethod
    def reserve_id(self) -> uuid.UUID:
        """Generates and reserves a resource ID to be claimed later during payload creation.

        Reservations are required when the caller needs to know the resource ID before
        the payload file or directory has been created (e.g., to name the file after the
        ID). The reserved ID must be provided as `resource_id` to one of the methods
        that create or add a payload.

        Returns:
            The reserved resource ID.
        """

    @abstractmethod
    async def create_file(
        self,
        agent_template_id: str | uuid.UUID,
        build_parameters: dict[str, Any],
        content: str | bytes | TextIO | BinaryIO,
        payload_data: dict[str, Any] | None = None,
        resource_id: str | uuid.UUID | None = None,
        name: str | None = None,
        description: str = "",
    ) -> PayloadProtocol:
        """Creates a file-based payload and associates it with an agent template.

        Build parameters are validated against the agent template before creating the
        resource. If `resource_id` is provided it must have been previously reserved via
        `reserve_id`. Emits a `PAYLOAD_CREATED` event.

        Args:
            agent_template_id: The ID of the agent template to
                associate with the payload.
            build_parameters: Parameters used to build the agent
                generator from the template (validated against the template).
            content: The file
                content to write to the repository.
            payload_data: Arbitrary metadata attached to the
                payload. When `None`, no extra metadata is stored.
            resource_id: A previously reserved ID to assign to
                this payload. When `None`, a new ID is generated automatically.
            name: A human-readable name for the payload file. When `None`,
                the resource UUID is used.
            description: An optional description for the payload.

        Returns:
            The created payload.

        Raises:
            AgentTemplateIDNotFoundError: If no agent template with the given ID exists.
            MissingRequiredAgentTemplateOptionError: If a required option is absent
                from `build_parameters`.
            AgentTemplateOptionNotFoundError: If `build_parameters` contains an unknown
                option name.
            AgentTemplateOptionValueValidationError: If an option value in
                `build_parameters` fails type or constraint validation.
            AgentTemplateValidatingFunctionError: If the agent template's validating
                function rejects the resolved options.
            ResourceIDReservationNotFoundError: If `resource_id` is provided but has no
                corresponding reservation.
            ResourceAlreadyExistsError: If an earlier attempt with `resource_id` failed
                and its content could not be removed from the repository.
            RepositoryResourceFileSystemError: If the file cannot be written to disk.
            RepositoryDatabaseError: If the payload metadata cannot be persisted to SQL.
            TypeError: If `payload_data` is not JSON serializable.
            UnicodeDecodeError: If `content` is a text stream carrying content that
                cannot be decoded.
        """

    @abstractmethod
    async def add_file(
        self,
        agent_template_id: str | uuid.UUID,
        build_parameters: dict[str, Any],
        path: pathlib.Path | str,
        payload_data: dict[str, Any] | None = None,
        resource_id: str | uuid.UUID | None = None,
        name: str | None = None,
        description: str = "",
        copy: bool = False,
    ) -> PayloadProtocol:
        """Registers an existing file on disk as a file-based payload.

        Unlike `create_file`, no new file is written. The file at `path`
        is moved (or copied when `copy=True`) into the repository. Build parameters
        are validated against the agent template before registration. If `resource_id`
        is provided it must have been previously reserved via `reserve_id`.
        Emits a `PAYLOAD_CREATED` event.

        Args:
            agent_template_id: The ID of the agent template to
                associate with the payload.
            build_parameters: Parameters used to build the agent
                generator from the template (validated against the template).
            path: Path to the existing file to register.
            payload_data: Arbitrary metadata attached to
                the payload. When `None`, no extra metadata is stored.
            resource_id: A previously reserved ID to
                assign to this payload. When `None`, a new ID is generated.
            name: A human-readable name for the payload file. When
                `None`, the original filename is used.
            description: An optional description for the payload.
            copy: When `False` (default) the source file is moved into the
                repository. When `True` the source file is copied and the original
                is left in place.

        Returns:
            The registered payload.

        Raises:
            AgentTemplateIDNotFoundError: If no agent template with the given ID
                exists.
            MissingRequiredAgentTemplateOptionError: If a required option is absent
                from `build_parameters`.
            AgentTemplateOptionNotFoundError: If `build_parameters` contains an unknown
                option name.
            AgentTemplateOptionValueValidationError: If an option value in
                `build_parameters` fails type or constraint validation.
            AgentTemplateValidatingFunctionError: If the agent template's validating
                function rejects the resolved options.
            ResourceIDReservationNotFoundError: If `resource_id` is provided but
                has no corresponding reservation.
            ResourceAlreadyExistsError: If an earlier attempt with `resource_id` failed
                and its content could not be removed from the repository.
            RepositoryResourceFileSystemError: If no file exists at `path`, or the file
                cannot be moved or copied into the repository.
            RepositoryDatabaseError: If the payload metadata cannot be persisted to SQL.
            TypeError: If `payload_data` is not JSON serializable.
        """

    @abstractmethod
    async def create_directory(
        self,
        agent_template_id: str | uuid.UUID,
        build_parameters: dict[str, Any],
        content: bytes | BinaryIO,
        payload_data: dict[str, Any] | None = None,
        resource_id: str | uuid.UUID | None = None,
        archive_file_format: Literal["zip", "tar", "gztar", "bztar", "xztar"] = "zip",
        name: str | None = None,
        description: str = "",
    ) -> PayloadProtocol:
        """Creates a directory-based payload by extracting an archive and associating it with an agent template.

        Build parameters are validated against the agent template before creating the
        resource. If `resource_id` is provided it must have been previously reserved via
        `reserve_id`. Emits a `PAYLOAD_CREATED` event.

        Args:
            agent_template_id: The ID of the agent template to
                associate with the payload.
            build_parameters: Parameters used to build the agent
                generator from the template (validated against the template).
            content: The archive content to
                extract into the repository directory.
            payload_data: Arbitrary metadata attached to the
                payload. When `None`, no extra metadata is stored.
            resource_id: A previously reserved ID to assign to
                this payload. When `None`, a new ID is generated automatically.
            archive_file_format: The
                format of the archive to extract. Defaults to `"zip"`.
            name: A human-readable name for the payload directory. When
                `None`, the resource UUID is used.
            description: An optional description for the payload.

        Returns:
            The created payload.

        Raises:
            AgentTemplateIDNotFoundError: If no agent template with the given ID exists.
            MissingRequiredAgentTemplateOptionError: If a required option is absent
                from `build_parameters`.
            AgentTemplateOptionNotFoundError: If `build_parameters` contains an unknown
                option name.
            AgentTemplateOptionValueValidationError: If an option value in
                `build_parameters` fails type or constraint validation.
            AgentTemplateValidatingFunctionError: If the agent template's validating
                function rejects the resolved options.
            ResourceIDReservationNotFoundError: If `resource_id` is provided but has no
                corresponding reservation.
            ResourceAlreadyExistsError: If an earlier attempt with `resource_id` failed
                and its content could not be removed from the repository.
            InvalidRepositoryDirectoryArchiveFileFormatError: If `content` cannot be
                unpacked as `archive_file_format`.
            RepositoryResourceFileSystemError: If the directory cannot be created or the
                archive cannot be unpacked into it.
            RepositoryDatabaseError: If the payload metadata cannot be persisted to SQL.
            TypeError: If `payload_data` is not JSON serializable.
        """

    @abstractmethod
    async def add_directory(
        self,
        agent_template_id: str | uuid.UUID,
        build_parameters: dict[str, Any],
        path: pathlib.Path | str,
        payload_data: dict[str, Any] | None = None,
        resource_id: str | uuid.UUID | None = None,
        name: str | None = None,
        description: str = "",
        copy: bool = False,
    ) -> PayloadProtocol:
        """Registers an existing directory on disk as a directory-based payload.

        Unlike `create_directory`, no archive is extracted and no new
        directory is created. The directory at `path` is moved (or copied when
        `copy=True`) into the repository. Build parameters are validated against
        the agent template before registration. If `resource_id` is provided it
        must have been previously reserved via `reserve_id`. Emits a
        `PAYLOAD_CREATED` event.

        Args:
            agent_template_id: The ID of the agent template to
                associate with the payload.
            build_parameters: Parameters used to build the agent
                generator from the template (validated against the template).
            path: Path to the existing directory to register.
            payload_data: Arbitrary metadata attached to
                the payload. When `None`, no extra metadata is stored.
            resource_id: A previously reserved ID to
                assign to this payload. When `None`, a new ID is generated.
            name: A human-readable name for the payload directory.
                When `None`, the original directory name is used.
            description: An optional description for the payload.
            copy: When `False` (default) the source directory is moved into
                the repository. When `True` the source directory is copied and the
                original is left in place.

        Returns:
            The registered payload.

        Raises:
            AgentTemplateIDNotFoundError: If no agent template with the given ID
                exists.
            MissingRequiredAgentTemplateOptionError: If a required option is absent
                from `build_parameters`.
            AgentTemplateOptionNotFoundError: If `build_parameters` contains an unknown
                option name.
            AgentTemplateOptionValueValidationError: If an option value in
                `build_parameters` fails type or constraint validation.
            AgentTemplateValidatingFunctionError: If the agent template's validating
                function rejects the resolved options.
            ResourceIDReservationNotFoundError: If `resource_id` is provided but
                has no corresponding reservation.
            ResourceAlreadyExistsError: If an earlier attempt with `resource_id` failed
                and its content could not be removed from the repository.
            RepositoryResourceFileSystemError: If no directory exists at `path`, or the
                directory or any file within it cannot be moved or copied into the
                repository.
            RepositoryDatabaseError: If the payload metadata cannot be persisted to SQL.
            TypeError: If `payload_data` is not JSON serializable.
        """

    @abstractmethod
    async def update(
        self,
        resource_id: str | uuid.UUID,
        name: str | None = None,
        description: str | None = None,
        agent_template_id: str | uuid.UUID | None = None,
        build_parameters: dict[str, Any] | None = None,
        payload_data: dict[str, Any] | None = None,
    ) -> PayloadProtocol:
        """Updates a payload's mutable metadata.

        `name` and `description` are updated in place when provided. The payload's stored
        `data` is only rebuilt when `agent_template_id` is passed, mirroring the parameters
        of the payload creation methods: the agent template is resolved and the supplied
        `build_parameters` are validated against it exactly as they would be on creation
        before the new metadata is recorded. When `agent_template_id` is omitted the
        existing `data` is left untouched. Emits a `PAYLOAD_UPDATED` event.

        Args:
            resource_id: The ID of the payload to update.
            name: A new human-readable name for the payload. When `None`, the existing
                name is preserved.
            description: A new description for the payload. When `None`, the existing
                description is preserved.
            agent_template_id: When provided, rebuilds the payload's `data` from this agent
                template. When omitted, the payload's existing data is left unchanged.
            build_parameters: Parameters used to build the agent generator from the
                template (validated against the template). Only used, and defaulted to an
                empty mapping, when `agent_template_id` is provided.
            payload_data: Arbitrary metadata attached to the payload. Only used when
                `agent_template_id` is provided.

        Returns:
            The updated payload.

        Raises:
            ResourceNotFoundError: If no payload with the given ID exists.
            RepositoryDatabaseError: If the updated metadata cannot be persisted to SQL.
            TypeError: If `payload_data` is not JSON serializable.
            AgentTemplateIDNotFoundError: If `agent_template_id` is provided but no
                agent template with that ID exists.
            MissingRequiredAgentTemplateOptionError: If `agent_template_id` is provided
                and a required option is absent from `build_parameters`.
            AgentTemplateOptionNotFoundError: If `agent_template_id` is provided and
                `build_parameters` contains an unknown option name.
            AgentTemplateOptionValueValidationError: If `agent_template_id` is provided
                and an option value in `build_parameters` fails type or constraint
                validation.
            AgentTemplateValidatingFunctionError: If `agent_template_id` is provided and
                the agent template's validating function rejects the resolved options.
        """

    @abstractmethod
    async def delete(self, resource_id: str | uuid.UUID) -> None:
        """Deletes a payload from disk and the repository.

        Emits a `PAYLOAD_DELETED` event that carries the payload as it was before it was
        deleted.

        Args:
            resource_id: The ID of the payload to delete.

        A payload whose file or directory is already missing from the repository
        directory is deleted successfully: the record is deregistered and the event is
        still emitted.

        Raises:
            ResourceNotFoundError: If no payload with the given ID exists.
            RepositoryResourceFileSystemError: If the payload's file or directory exists
                on disk but cannot be deleted.
            RepositoryDatabaseError: If the metadata cannot be deleted from SQL.
        """

    @abstractmethod
    def get(self, resource_id: str | uuid.UUID) -> PayloadProtocol:
        """Returns a payload by its ID.

        Args:
            resource_id: The ID of the payload to retrieve.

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

        Without arguments, every payload is returned, oldest first.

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
