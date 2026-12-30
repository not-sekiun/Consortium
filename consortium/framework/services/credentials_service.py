import uuid
from abc import abstractmethod
from collections.abc import Collection, Mapping, Sequence
from typing import TYPE_CHECKING, Protocol

from consortium.api.models.enums import CredentialStatus, CredentialType

if TYPE_CHECKING:
    from pydantic import JsonValue

    from consortium.api.models.credential_models import CredentialSort
    from consortium.framework.objects.credential_objects import (
        Credential,
        CredentialBulkCreateResult,
        CredentialCreateResult,
        CredentialInput,
        CredentialSecret,
        CredentialSighting,
    )


class CredentialsServiceProtocol(Protocol):
    """Stores and deduplicates the structured credentials harvested by agents.

    Repeated harvests of the same secret for the same identity merge into one
    `Credential`, recording each distinct source as a `CredentialSighting`. Metadata
    snapshots and events never carry the raw secret: it is fetched only through
    `get_secret`.
    """

    @abstractmethod
    async def create(
        self,
        secret: str,
        secret_type: CredentialType,
        username: str | None = None,
        realm: str | None = None,
        status: CredentialStatus = CredentialStatus.UNVERIFIED,
        description: str = "",
        tags: Sequence[str] = (),
        credential_data: Mapping[str, JsonValue] | None = None,
        agent_id: str | uuid.UUID | None = None,
        task_id: str | uuid.UUID | None = None,
        artifact_id: str | uuid.UUID | None = None,
        host: str | None = None,
        origin: str = "",
    ) -> CredentialCreateResult:
        """Ingests a single credential, deduplicating it against existing records.

        A credential's identity is `(realm, username, secret_type, secret_hash)`. When no
        credential with that identity exists a new one is created and a
        `CREDENTIAL_CREATED` event is emitted; otherwise the harvest merges into the
        existing credential (unioning tags, filling an empty description, adding missing
        `credential_data` keys, and never changing its status) and a `CREDENTIAL_UPDATED`
        event is emitted. When any provenance field (`agent_id`, `task_id`,
        `artifact_id`, `host`, or a non-empty `origin`) is supplied, the source is
        recorded as a sighting; a distinct source increments the credential's sighting
        count, while an identical one only refreshes its last-seen time.

        Args:
            secret: The plaintext secret. Stored verbatim (leading and trailing
                whitespace is significant) and never returned in a metadata snapshot or
                event.
            secret_type: The kind of secret.
            realm: The realm, domain or scope the credential belongs to. Trimmed; an
                empty or whitespace-only value is stored as no realm. Casing is preserved.
            username: The account the credential is for. Trimmed; an empty or
                whitespace-only value is stored as no username. Casing is preserved.
            status: The verification status. Defaults to `UNVERIFIED`.
            description: A human-readable note about the credential.
            tags: Labels for the credential. Trimmed, deduplicated and sorted.
            credential_data: Free-form structured data about the credential.
            agent_id: The ID of the agent that harvested the credential, recorded as a
                sighting and resolved to an attribution snapshot.
            task_id: The ID of the task the credential was harvested by, recorded on the
                sighting.
            artifact_id: The ID of the artifact the credential was extracted from,
                recorded on the sighting. Not a foreign key: deleting the artifact never
                affects the credential.
            host: The host the credential was observed on, recorded on the sighting.
            origin: A short free-form note on where the credential came from, recorded on
                the sighting.

        Returns:
            The affected credential snapshot and whether it was newly created.

        Raises:
            EmptyCredentialSecretError: If `secret` is empty.
            InvalidCredentialFieldError: If a field fails validation.
            AgentNotFoundError: If `agent_id` is supplied but no agent with that ID is
                registered.
            CredentialsDatabaseError: If the write fails.
        """

    @abstractmethod
    async def create_many(
        self,
        items: Sequence[CredentialInput],
    ) -> CredentialBulkCreateResult:
        """Ingests a batch of credentials in a single transaction.

        Intended for large dumps (such as a `secretsdump` or `ntds.dit` extraction). All
        items are validated before any write, so an invalid item fails the whole batch
        without changing anything. Deduplication applies both within the batch and
        against existing records. A single `CREDENTIALS_BULK_INGESTED` summary event is
        emitted when the batch is non-empty; an empty batch writes nothing and emits no
        event.

        Args:
            items: The credentials to ingest.

        Returns:
            How many credentials were created and merged, and the unique affected
            credential snapshots in deterministic order.

        Raises:
            EmptyCredentialSecretError: If any item has an empty secret.
            InvalidCredentialFieldError: If any item fails validation.
            AgentNotFoundError: If an item supplies an `agent_id` that no registered
                agent has.
            CredentialsDatabaseError: If the write fails.
        """

    @abstractmethod
    async def get(self, credential_id: str | uuid.UUID) -> Credential:
        """Returns a credential metadata snapshot by its ID.

        Args:
            credential_id: The ID of the credential.

        Returns:
            The credential snapshot, without its secret.

        Raises:
            CredentialNotFoundError: If no credential with the given ID exists.
            CredentialsDatabaseError: If the query fails.
        """

    @abstractmethod
    async def find(self, credential_id: str | uuid.UUID) -> Credential | None:
        """Returns a credential metadata snapshot by its ID, or `None`.

        Args:
            credential_id: The ID of the credential.

        Returns:
            The credential snapshot, or `None` if `credential_id` is not a valid UUID or
            no credential with that ID exists.

        Raises:
            CredentialsDatabaseError: If the query fails.
        """

    @abstractmethod
    async def get_all(
        self,
        realm: str | None = None,
        username: str | None = None,
        secret_type: CredentialType | None = None,
        status: CredentialStatus | None = None,
        tag: str | None = None,
        secret_hash: str | None = None,
        agent_id: str | uuid.UUID | None = None,
        artifact_id: str | uuid.UUID | None = None,
        ids: Collection[str | uuid.UUID] | None = None,
        id_prefix: str | None = None,
        search: str | None = None,
        sort: CredentialSort = "datetime_first_seen",
        limit: int | None = None,
        offset: int | None = None,
    ) -> list[Credential]:
        """Returns the credentials that match every filter, sorted and then paged.

        Without arguments, every credential is returned, oldest first.

        Args:
            realm: Only credentials in this realm.
            username: Only credentials for this username.
            secret_type: Only credentials of this type.
            status: Only credentials in this status.
            tag: Only credentials carrying this tag.
            secret_hash: Only credentials with this secret hash (to correlate the same
                secret seen across accounts).
            agent_id: Only credentials with a sighting attributed to this agent. A value
                that is not a valid UUID matches no credentials.
            artifact_id: Only credentials with a sighting from this artifact. A value that
                is not a valid UUID matches no credentials.
            ids: Only credentials with these IDs. An empty collection matches no
                credentials. IDs that no credential has, and values that are not valid
                UUIDs, are left out.
            id_prefix: Only credentials whose ID starts with this. Case and hyphens do
                not matter. A prefix that no UUID can have matches no credentials.
            search: Only credentials whose realm, username or description contains this
                text, ignoring case. No character is a wildcard.
            sort: The field to sort by, or `-field` for descending. `username` ignores
                case, and credentials without one come first. Credentials with the same
                value are ordered by ID.
            limit: The most credentials to return. When `None`, all matching credentials
                are returned.
            offset: How many matching credentials to skip, in the order of `sort`.
                Credentials created, deleted or seen again between two calls can shift a
                page.

        Returns:
            The matching credential snapshots. Empty if none match.

        Raises:
            InvalidPageError: If `limit` is below 1 or `offset` is below 0.
            InvalidCredentialFieldError: If a filter value is invalid.
            CredentialsDatabaseError: If the query fails.
        """

    @abstractmethod
    async def get_secret(self, credential_id: str | uuid.UUID) -> CredentialSecret:
        """Returns the plaintext secret of a credential.

        The returned `CredentialSecret` redacts the secret from its `repr`.

        Args:
            credential_id: The ID of the credential.

        Returns:
            The credential's secret bundle.

        Raises:
            CredentialNotFoundError: If no credential with the given ID exists.
            CredentialsDatabaseError: If the query fails.
        """

    @abstractmethod
    async def get_sightings(
        self,
        credential_id: str | uuid.UUID,
    ) -> list[CredentialSighting]:
        """Returns every recorded sighting of a credential, oldest first.

        Args:
            credential_id: The ID of the credential.

        Returns:
            The credential's sightings, oldest first. Empty if the credential has none.

        Raises:
            CredentialNotFoundError: If no credential with the given ID exists.
            CredentialsDatabaseError: If the query fails.
        """

    @abstractmethod
    async def update(
        self,
        credential_id: str | uuid.UUID,
        status: CredentialStatus | None = None,
        description: str | None = None,
        tags: Sequence[str] | None = None,
        credential_data: Mapping[str, JsonValue] | None = None,
    ) -> Credential:
        """Updates a credential's mutable metadata.

        The identity fields (`realm`, `username`, `secret_type`, `secret`) are immutable;
        a changed password or a cracked hash is ingested as a new credential. A
        `CREDENTIAL_UPDATED` event is emitted only when at least one field actually
        changes.

        Args:
            credential_id: The ID of the credential.
            status: The new verification status. When `None`, left unchanged.
            description: The new description. When `None`, left unchanged.
            tags: The new tags, replacing the current ones. When `None`, left unchanged.
            credential_data: The new structured data, replacing the current data. When
                `None`, left unchanged.

        Returns:
            The updated credential snapshot.

        Raises:
            CredentialNotFoundError: If no credential with the given ID exists.
            InvalidCredentialFieldError: If a supplied field fails validation.
            CredentialsDatabaseError: If the write fails.
        """

    @abstractmethod
    async def delete(self, credential_id: str | uuid.UUID) -> None:
        """Deletes a credential and all of its sightings.

        Emits a `CREDENTIAL_DELETED` event carrying the deleted credential's metadata.

        Args:
            credential_id: The ID of the credential to delete.

        Raises:
            CredentialNotFoundError: If no credential with the given ID exists.
            CredentialsDatabaseError: If the write fails.
        """
