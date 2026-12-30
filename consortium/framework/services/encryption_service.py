import uuid
from abc import abstractmethod
from collections.abc import Collection, Sequence
from typing import TYPE_CHECKING, Literal, Protocol

from pydantic import JsonValue

if TYPE_CHECKING:
    from consortium.api.models.encryption_models import (
        EncryptionKeySort,
        EncryptionProfileSort,
    )
    from consortium.api.models.enums import EncryptionKeyAlgorithm, EncryptionKeyKind
    from consortium.framework.crypto import PipelineSpecModel, TransformPipeline
    from consortium.framework.objects.encryption_objects import (
        EncryptionKey,
        EncryptionKeySecret,
        EncryptionProfile,
    )


class EncryptionServiceProtocol(Protocol):
    """Manages shared C2 cryptographic material and named transform pipelines.

    Keys and certificates (`EncryptionKey`) and packing profiles (`EncryptionProfile`)
    live in one shared pool so listeners, agent generators, stagers and plugins can
    reference the same key or profile. Normal reads expose metadata and public material
    only; secret bytes are fetched explicitly through `get_key_secret`.
    """

    @abstractmethod
    async def create_symmetric_key(
        self,
        name: str,
        algorithm: EncryptionKeyAlgorithm,
        length: int | None = None,
        description: str = "",
        key_data: dict[str, JsonValue] | None = None,
    ) -> EncryptionKey:
        """Generates and stores a random symmetric key.

        Args:
            name: A unique, non-UUID name for the key.
            algorithm: The symmetric algorithm the key is for. Fixed-size algorithms
                (AES, ChaCha20-Poly1305) reject a mismatched `length`. `HMAC_SHA256`
                defaults to 32 bytes (at least 16); `XOR` defaults to 32 bytes (at least
                1).
            length: The key length in bytes, for variable-length algorithms.
            description: A human-readable description.
            key_data: Free-form metadata, never interpreted by the core.

        Returns:
            The created key's metadata.

        Raises:
            InvalidEncryptionKeyNameError: If `name` is invalid.
            InvalidEncryptionMetadataError: If `description` or `key_data` cannot be
                stored as UTF-8 text and JSON, or `key_data` is nested more than 64
                levels deep.
            EncryptionKeyNameAlreadyExistsError: If `name` is already in use.
            EncryptionKeyAlgorithmMismatchError: If `algorithm` is not symmetric.
            InvalidEncryptionKeyMaterialError: If `length` is invalid for `algorithm`.
            EncryptionDatabaseError: If the key cannot be persisted.
        """

    @abstractmethod
    async def import_symmetric_key(
        self,
        name: str,
        algorithm: EncryptionKeyAlgorithm,
        secret_bytes: bytes,
        description: str = "",
        key_data: dict[str, JsonValue] | None = None,
    ) -> EncryptionKey:
        """Stores an existing symmetric key.

        Args:
            name: A unique, non-UUID name for the key.
            algorithm: The symmetric algorithm the key is for.
            secret_bytes: The raw key material, of a length valid for `algorithm`.
            description: A human-readable description.
            key_data: Free-form metadata, never interpreted by the core.

        Returns:
            The imported key's metadata.

        Raises:
            InvalidEncryptionKeyNameError: If `name` is invalid.
            InvalidEncryptionMetadataError: If `description` or `key_data` cannot be
                stored as UTF-8 text and JSON, or `key_data` is nested more than 64
                levels deep.
            EncryptionKeyNameAlreadyExistsError: If `name` is already in use.
            EncryptionKeyAlgorithmMismatchError: If `algorithm` is not symmetric.
            InvalidEncryptionKeyMaterialError: If `secret_bytes` is invalid for
                `algorithm`.
            EncryptionDatabaseError: If the key cannot be persisted.
        """

    @abstractmethod
    async def create_keypair(
        self,
        name: str,
        algorithm: EncryptionKeyAlgorithm,
        description: str = "",
        key_data: dict[str, JsonValue] | None = None,
    ) -> EncryptionKey:
        """Generates and stores an asymmetric keypair.

        Args:
            name: A unique, non-UUID name for the key.
            algorithm: `X25519`, `ED25519`, `RSA_2048`, `RSA_3072` or `RSA_4096`.
            description: A human-readable description.
            key_data: Free-form metadata, never interpreted by the core.

        Returns:
            The created key's metadata, including its public material.

        Raises:
            InvalidEncryptionKeyNameError: If `name` is invalid.
            InvalidEncryptionMetadataError: If `description` or `key_data` cannot be
                stored as UTF-8 text and JSON, or `key_data` is nested more than 64
                levels deep.
            EncryptionKeyNameAlreadyExistsError: If `name` is already in use.
            EncryptionKeyAlgorithmMismatchError: If `algorithm` is not asymmetric.
            EncryptionDatabaseError: If the key cannot be persisted.
        """

    @abstractmethod
    async def import_keypair(
        self,
        name: str,
        algorithm: EncryptionKeyAlgorithm,
        private_key: bytes,
        public_key: bytes | None = None,
        description: str = "",
        key_data: dict[str, JsonValue] | None = None,
    ) -> EncryptionKey:
        """Stores an existing asymmetric keypair.

        Args:
            name: A unique, non-UUID name for the key.
            algorithm: The asymmetric algorithm the key is for.
            private_key: The raw (X25519/Ed25519) or unencrypted PEM (RSA) private key.
                An RSA key is stored as PKCS#8.
            public_key: The matching public key. When given, it is verified against the
                one derived from `private_key`.
            description: A human-readable description.
            key_data: Free-form metadata, never interpreted by the core.

        Returns:
            The imported key's metadata, including its public material.

        Raises:
            InvalidEncryptionKeyNameError: If `name` is invalid.
            InvalidEncryptionMetadataError: If `description` or `key_data` cannot be
                stored as UTF-8 text and JSON, or `key_data` is nested more than 64
                levels deep.
            EncryptionKeyNameAlreadyExistsError: If `name` is already in use.
            EncryptionKeyAlgorithmMismatchError: If `algorithm` is not asymmetric.
            InvalidEncryptionKeyMaterialError: If the key material is invalid, has the
                wrong modulus size, or `public_key` does not match `private_key`.
            EncryptionDatabaseError: If the key cannot be persisted.
        """

    @abstractmethod
    async def create_tls_certificate(
        self,
        name: str,
        common_name: str,
        san_dns_names: Sequence[str] = (),
        san_ip_addresses: Sequence[str] = (),
        validity_days: int = 365,
        key_type: Literal["ecdsa", "rsa"] = "ecdsa",
        rsa_key_size: int = 2048,
        is_ca: bool = False,
        issuer_key_id: str | uuid.UUID | None = None,
        description: str = "",
        key_data: dict[str, JsonValue] | None = None,
    ) -> EncryptionKey:
        """Generates and stores an X.509 TLS certificate and its private key.

        With no `issuer_key_id`, the certificate is self-signed (a leaf, or a CA when
        `is_ca`). With an `issuer_key_id`, it is a leaf signed by that managed CA key.

        Args:
            name: A unique, non-UUID name for the key.
            common_name: The certificate Common Name.
            san_dns_names: DNS Subject Alternative Names.
            san_ip_addresses: IP Subject Alternative Names.
            validity_days: The certificate lifetime in days.
            key_type: `"ecdsa"` or `"rsa"`.
            rsa_key_size: The RSA modulus size in bits when `key_type` is `"rsa"`.
            is_ca: Whether to mark the certificate as a Certificate Authority.
            issuer_key_id: The managed CA key to sign the leaf with, or `None` to
                self-sign.
            description: A human-readable description.
            key_data: Free-form metadata, never interpreted by the core.

        Returns:
            The created certificate's metadata, including its certificate PEM and parsed
            details.

        Raises:
            InvalidEncryptionKeyNameError: If `name` is invalid.
            InvalidEncryptionMetadataError: If `description` or `key_data` cannot be
                stored as UTF-8 text and JSON, or `key_data` is nested more than 64
                levels deep.
            EncryptionKeyNameAlreadyExistsError: If `name` is already in use.
            EncryptionKeyNotFoundError: If `issuer_key_id` names no key.
            EncryptionKeyAlgorithmMismatchError: If the issuer is not a CA certificate.
            InvalidEncryptionKeyMaterialError: If `is_ca` is combined with
                `issuer_key_id`.
            InvalidCryptoParameterError: If a certificate parameter is invalid, or the
                issuer may not sign certificates, has expired or is not valid yet.
            EncryptionDatabaseError: If the certificate cannot be persisted.
        """

    @abstractmethod
    async def import_tls_certificate(
        self,
        name: str,
        certificate_pem: bytes,
        private_key_pem: bytes,
        description: str = "",
        key_data: dict[str, JsonValue] | None = None,
    ) -> EncryptionKey:
        """Stores an existing X.509 certificate and its private key.

        Args:
            name: A unique, non-UUID name for the key.
            certificate_pem: The PEM-encoded X.509 certificate, optionally followed by
                the rest of its chain. Anything else in it, such as a private key, is
                not stored.
            private_key_pem: The unencrypted PEM-encoded private key matching the
                certificate. It is stored as PKCS#8.
            description: A human-readable description.
            key_data: Free-form metadata, never interpreted by the core.

        Returns:
            The imported certificate's metadata.

        Raises:
            InvalidEncryptionKeyNameError: If `name` is invalid.
            InvalidEncryptionMetadataError: If `description` or `key_data` cannot be
                stored as UTF-8 text and JSON, or `key_data` is nested more than 64
                levels deep.
            EncryptionKeyNameAlreadyExistsError: If `name` is already in use.
            InvalidEncryptionKeyMaterialError: If the PEMs are invalid, do not match, or
                the key type is unsupported.
            EncryptionDatabaseError: If the certificate cannot be persisted.
        """

    @abstractmethod
    async def get_key(self, key_id: str | uuid.UUID) -> EncryptionKey:
        """Returns a key's metadata by its ID.

        Raises:
            EncryptionKeyNotFoundError: If no key has the ID.
            EncryptionDatabaseError: If the key cannot be read.
        """

    @abstractmethod
    async def find_key(self, key_id: str | uuid.UUID) -> EncryptionKey | None:
        """Returns a key's metadata by its ID, or `None` if none has it.

        Raises:
            EncryptionDatabaseError: If the key cannot be read.
        """

    @abstractmethod
    async def get_key_by_name(self, name: str) -> EncryptionKey:
        """Returns a key's metadata by its name.

        Raises:
            EncryptionKeyNotFoundError: If no key has the name.
            EncryptionDatabaseError: If the key cannot be read.
        """

    @abstractmethod
    async def find_key_by_name(self, name: str) -> EncryptionKey | None:
        """Returns a key's metadata by its name, or `None` if none has it.

        Raises:
            EncryptionDatabaseError: If the key cannot be read.
        """

    @abstractmethod
    async def get_all_keys(
        self,
        kind: EncryptionKeyKind | None = None,
        algorithm: EncryptionKeyAlgorithm | None = None,
        ids: Collection[str | uuid.UUID] | None = None,
        id_prefix: str | None = None,
        search: str | None = None,
        sort: EncryptionKeySort = "datetime_created",
        limit: int | None = None,
        offset: int | None = None,
    ) -> list[EncryptionKey]:
        """Returns the metadata of the keys that match every filter, sorted and then paged.

        Without arguments, every key is returned, oldest first.

        Args:
            kind: Only keys of this kind.
            algorithm: Only keys for this algorithm.
            ids: Only keys with these IDs. An empty collection matches no keys. IDs
                that none has, and values that are not valid UUIDs, are left out.
            id_prefix: Only keys whose ID starts with this. Case and hyphens do not
                matter. A prefix that no UUID can have matches no keys.
            search: Only keys whose name or description contains this text, ignoring
                case. No character is a wildcard.
            sort: The field to sort by, or `-field` for descending. `name` ignores case.
                Keys with the same value are ordered by ID.
            limit: The most keys to return. When `None`, all matching keys are
                returned.
            offset: How many matching keys to skip, in the order of `sort`. Keys
                created or deleted between two calls can shift a page.

        Returns:
            The matching keys' metadata. Empty if there are none.

        Raises:
            InvalidPageError: If `limit` is below 1 or `offset` is below 0.
            EncryptionDatabaseError: If the keys cannot be read.
        """

    @abstractmethod
    async def get_key_secret(self, key_id: str | uuid.UUID) -> EncryptionKeySecret:
        """Returns a key's secret material by its ID.

        Raises:
            EncryptionKeyNotFoundError: If no key has the ID.
            EncryptionDatabaseError: If the key cannot be read.
        """

    @abstractmethod
    async def update_key(
        self,
        key_id: str | uuid.UUID,
        name: str | None = None,
        description: str | None = None,
        key_data: dict[str, JsonValue] | None = None,
    ) -> EncryptionKey:
        """Updates a key's metadata. Key material is immutable.

        Renaming a key never breaks a profile, which stores canonical key IDs.

        Args:
            key_id: The key to update.
            name: A new unique, non-UUID name, or `None` to keep it.
            description: A new description, or `None` to keep it.
            key_data: New free-form metadata, or `None` to keep it.

        Returns:
            The updated key's metadata.

        Raises:
            EncryptionKeyNotFoundError: If no key has the ID.
            InvalidEncryptionKeyNameError: If `name` is invalid.
            InvalidEncryptionMetadataError: If `description` or `key_data` cannot be
                stored as UTF-8 text and JSON, or `key_data` is nested more than 64
                levels deep.
            EncryptionKeyNameAlreadyExistsError: If `name` is already in use.
            EncryptionDatabaseError: If the update cannot be persisted.
        """

    @abstractmethod
    async def delete_key(self, key_id: str | uuid.UUID) -> None:
        """Deletes a key by its ID.

        Raises:
            EncryptionKeyNotFoundError: If no key has the ID.
            EncryptionKeyInUseError: If a profile still references the key.
            EncryptionDatabaseError: If the key cannot be deleted.
        """

    @abstractmethod
    async def create_profile(
        self,
        name: str,
        spec: PipelineSpecModel,
        description: str = "",
        profile_data: dict[str, JsonValue] | None = None,
    ) -> EncryptionProfile:
        """Creates a named packing profile from a pipeline specification.

        Each key reference in `spec` may name a key by its ID or its name; both are
        rewritten to the canonical key ID. Each key-bearing step must reference a key of
        the algorithm that step requires.

        Args:
            name: A unique, non-UUID name for the profile.
            spec: The pipeline specification.
            description: A human-readable description.
            profile_data: Free-form metadata, never interpreted by the core.

        Returns:
            The created profile.

        Raises:
            InvalidEncryptionProfileNameError: If `name` is invalid.
            InvalidEncryptionMetadataError: If `description` or `profile_data` cannot
                be stored as UTF-8 text and JSON, or `profile_data` is nested more than
                64 levels deep.
            EncryptionProfileNameAlreadyExistsError: If `name` is already in use.
            EncryptionKeyNotFoundError: If a referenced key does not exist.
            EncryptionKeyAlgorithmMismatchError: If a referenced key's algorithm does
                not match its step.
            EncryptionDatabaseError: If the profile cannot be persisted.
        """

    @abstractmethod
    async def get_profile(self, profile_id: str | uuid.UUID) -> EncryptionProfile:
        """Returns a profile by its ID.

        Raises:
            EncryptionProfileNotFoundError: If no profile has the ID.
            EncryptionDatabaseError: If the profile cannot be read.
        """

    @abstractmethod
    async def find_profile(
        self, profile_id: str | uuid.UUID
    ) -> EncryptionProfile | None:
        """Returns a profile by its ID, or `None` if none has it.

        Raises:
            EncryptionDatabaseError: If the profile cannot be read.
        """

    @abstractmethod
    async def get_profile_by_name(self, name: str) -> EncryptionProfile:
        """Returns a profile by its name.

        Raises:
            EncryptionProfileNotFoundError: If no profile has the name.
            EncryptionDatabaseError: If the profile cannot be read.
        """

    @abstractmethod
    async def find_profile_by_name(self, name: str) -> EncryptionProfile | None:
        """Returns a profile by its name, or `None` if none has it.

        Raises:
            EncryptionDatabaseError: If the profile cannot be read.
        """

    @abstractmethod
    async def get_all_profiles(
        self,
        ids: Collection[str | uuid.UUID] | None = None,
        id_prefix: str | None = None,
        search: str | None = None,
        sort: EncryptionProfileSort = "datetime_created",
        limit: int | None = None,
        offset: int | None = None,
    ) -> list[EncryptionProfile]:
        """Returns the profiles that match every filter, sorted and then paged.

        Without arguments, every profile is returned, oldest first.

        Args:
            ids: Only profiles with these IDs. An empty collection matches no profiles. IDs
                that none has, and values that are not valid UUIDs, are left out.
            id_prefix: Only profiles whose ID starts with this. Case and hyphens do not
                matter. A prefix that no UUID can have matches no profiles.
            search: Only profiles whose name or description contains this text, ignoring
                case. No character is a wildcard.
            sort: The field to sort by, or `-field` for descending. `name` ignores case.
                Profiles with the same value are ordered by ID.
            limit: The most profiles to return. When `None`, all matching profiles are
                returned.
            offset: How many matching profiles to skip, in the order of `sort`. Profiles
                created or deleted between two calls can shift a page.

        Returns:
            The matching profiles. Empty if there are none.

        Raises:
            InvalidPageError: If `limit` is below 1 or `offset` is below 0.
            EncryptionDatabaseError: If the profiles cannot be read.
        """

    @abstractmethod
    async def update_profile(
        self,
        profile_id: str | uuid.UUID,
        name: str | None = None,
        spec: PipelineSpecModel | None = None,
        description: str | None = None,
        profile_data: dict[str, JsonValue] | None = None,
    ) -> EncryptionProfile:
        """Updates a profile.

        When `spec` is given, it is re-validated and re-normalized, and the profile's
        key references are replaced.

        Args:
            profile_id: The profile to update.
            name: A new unique, non-UUID name, or `None` to keep it.
            spec: A new pipeline specification, or `None` to keep it.
            description: A new description, or `None` to keep it.
            profile_data: New free-form metadata, or `None` to keep it.

        Returns:
            The updated profile.

        Raises:
            EncryptionProfileNotFoundError: If no profile has the ID.
            InvalidEncryptionProfileNameError: If `name` is invalid.
            InvalidEncryptionMetadataError: If `description` or `profile_data` cannot
                be stored as UTF-8 text and JSON, or `profile_data` is nested more than
                64 levels deep.
            EncryptionProfileNameAlreadyExistsError: If `name` is already in use.
            EncryptionKeyNotFoundError: If a referenced key does not exist.
            EncryptionKeyAlgorithmMismatchError: If a referenced key's algorithm does
                not match its step.
            EncryptionDatabaseError: If the update cannot be persisted.
        """

    @abstractmethod
    async def delete_profile(self, profile_id: str | uuid.UUID) -> None:
        """Deletes a profile by its ID.

        Raises:
            EncryptionProfileNotFoundError: If no profile has the ID.
            EncryptionDatabaseError: If the profile cannot be deleted.
        """

    @abstractmethod
    async def resolve_pipeline(self, profile_id: str | uuid.UUID) -> TransformPipeline:
        """Builds a runnable pipeline from a profile and its keys.

        Loads the profile and every key it references in one transaction, so a
        hot-path caller can hydrate the pipeline once and run synchronous
        `pack()`/`unpack()` per packet without further database access.

        Raises:
            EncryptionProfileNotFoundError: If no profile has the ID.
            InvalidCryptoParameterError: If a key is invalid for its step.
            EncryptionDatabaseError: If the profile or its keys cannot be read.
        """

    @abstractmethod
    async def encrypt(
        self, key_id: str | uuid.UUID, plaintext: bytes, aad: bytes = b""
    ) -> bytes:
        """Encrypts `plaintext` with a managed key.

        Allowed for `AES_*_GCM`, `CHACHA20_POLY1305`, `XOR` and `RSA_*` keys. `aad` is
        accepted only by AEAD algorithms.

        Raises:
            EncryptionKeyNotFoundError: If no key has the ID.
            EncryptionKeyAlgorithmMismatchError: If the key's algorithm cannot encrypt.
            InvalidCryptoParameterError: If `aad` is given for a non-AEAD key, or the
                plaintext is invalid for the key.
            EncryptionDatabaseError: If the key cannot be read.
        """

    @abstractmethod
    async def decrypt(
        self, key_id: str | uuid.UUID, ciphertext: bytes, aad: bytes = b""
    ) -> bytes:
        """Decrypts `ciphertext` with a managed key. The inverse of `encrypt`.

        Raises:
            EncryptionKeyNotFoundError: If no key has the ID.
            EncryptionKeyAlgorithmMismatchError: If the key's algorithm cannot decrypt.
            InvalidCryptoParameterError: If `aad` is given for a non-AEAD key.
            DecryptionError: If decryption or authentication fails.
            EncryptionDatabaseError: If the key cannot be read.
        """

    @abstractmethod
    async def pack(
        self, profile_id: str | uuid.UUID, data: bytes, aad: bytes = b""
    ) -> bytes:
        """Resolves a profile's pipeline and packs `data` through it.

        Raises:
            EncryptionProfileNotFoundError: If no profile has the ID.
            InvalidCryptoParameterError: If a key is invalid for its step.
            FramingError: If the data is too long for a length prefix step.
            EncryptionDatabaseError: If the profile or its keys cannot be read.
        """

    @abstractmethod
    async def unpack(
        self, profile_id: str | uuid.UUID, data: bytes, aad: bytes = b""
    ) -> bytes:
        """Resolves a profile's pipeline and unpacks `data` through it.

        Raises:
            EncryptionProfileNotFoundError: If no profile has the ID.
            InvalidCryptoParameterError: If a key is invalid for its step.
            DecryptionError, EncodingError, CompressionError, FramingError: If a step
                fails to reverse.
            EncryptionDatabaseError: If the profile or its keys cannot be read.
        """

    @abstractmethod
    async def sign(self, key_id: str | uuid.UUID, data: bytes) -> bytes:
        """Signs `data` with an `ED25519` key.

        Raises:
            EncryptionKeyNotFoundError: If no key has the ID.
            EncryptionKeyAlgorithmMismatchError: If the key is not `ED25519`.
            EncryptionDatabaseError: If the key cannot be read.
        """

    @abstractmethod
    async def verify(
        self, key_id: str | uuid.UUID, data: bytes, signature: bytes
    ) -> None:
        """Verifies an `ED25519` signature over `data`.

        Raises:
            EncryptionKeyNotFoundError: If no key has the ID.
            EncryptionKeyAlgorithmMismatchError: If the key is not `ED25519`.
            SignatureVerificationError: If the signature does not match.
            EncryptionDatabaseError: If the key cannot be read.
        """

    @abstractmethod
    async def derive_session_key(
        self,
        key_id: str | uuid.UUID,
        peer_public_key: bytes,
        length: int = 32,
        salt: bytes | None = None,
        info: bytes = b"",
    ) -> bytes:
        """Derives a symmetric key from an `X25519` exchange with `peer_public_key`.

        Raises:
            EncryptionKeyNotFoundError: If no key has the ID.
            EncryptionKeyAlgorithmMismatchError: If the key is not `X25519`.
            InvalidCryptoParameterError: If the peer key or derivation parameters are
                invalid.
            EncryptionDatabaseError: If the key cannot be read.
        """
