import asyncio
import json
import re
import uuid
from collections.abc import Collection, Coroutine, Sequence
from typing import Any, Literal, NoReturn

from cryptography import x509
from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed25519, rsa, x25519
from cryptography.hazmat.primitives.asymmetric.types import PrivateKeyTypes
from loguru import logger
from pydantic import JsonValue

from consortium.api.models.encryption_models import (
    EncryptionKeySort,
    EncryptionProfileSort,
)
from consortium.api.models.enums import (
    EncryptionKeyAlgorithm,
    EncryptionKeyKind,
    EventType,
)
from consortium.framework._core.logger_type import LoggerType
from consortium.framework.crypto import (
    AesCbcHmacStepModel,
    AesGcmStepModel,
    AesGcmTransform,
    ChaCha20Poly1305StepModel,
    ChaCha20Poly1305Transform,
    PipelineSpecModel,
    TransformPipeline,
    XorStepModel,
    XorTransform,
    ed25519_sign,
    ed25519_verify,
    generate_ed25519_keypair,
    generate_rsa_keypair,
    generate_self_signed_tls_certificate,
    generate_signed_tls_certificate,
    generate_symmetric_key,
    generate_x25519_keypair,
    rsa_oaep_decrypt,
    rsa_oaep_encrypt,
    x25519_derive_key,
)
from consortium.framework.framework_exceptions.crypto_framework_exceptions import (
    InvalidCryptoParameterError,
)
from consortium.framework.objects.encryption_objects import (
    ENCRYPTION_NAME_MAX_LENGTH,
    EncryptionKey,
    EncryptionKeySecret,
    EncryptionProfile,
    EncryptionTlsCertificateInfo,
    algorithm_kind,
    is_valid_encryption_name,
    rsa_modulus_bits,
    symmetric_fixed_length,
    symmetric_variable_length,
)
from consortium.framework.service_exceptions.encryption_service_exceptions import (
    EncryptionDatabaseError,
    EncryptionKeyAlgorithmMismatchError,
    EncryptionKeyInUseError,
    EncryptionKeyNameAlreadyExistsError,
    EncryptionKeyNotFoundError,
    EncryptionProfileNameAlreadyExistsError,
    EncryptionProfileNotFoundError,
    InvalidEncryptionKeyMaterialError,
    InvalidEncryptionKeyNameError,
    InvalidEncryptionMetadataError,
    InvalidEncryptionProfileNameError,
)
from consortium.framework.services.encryption_service import (
    EncryptionServiceProtocol,
)
from consortium.server.database.encryption_database import (
    EncryptionDatabase,
    KeyDeletionResult,
)
from consortium.server.exceptions.infrastructure_exceptions.database_exceptions import (
    BaseDatabaseError,
    DatabaseIntegrityError,
    DatabaseReferenceNotFoundError,
)
from consortium.server.services.events_service import EventsService
from consortium.server.utils.background_task_utils import run_async_background_task
from consortium.server.utils.collection_utils import check_page
from consortium.server.utils.error_utils import (
    log_and_propagate_error_on_service_method,
)
from consortium.server.utils.uuid_utils import parse_uuid, parse_uuids

# Which symmetric algorithms encrypt/decrypt as AEAD (and so accept associated data).
_AEAD_ALGORITHMS = frozenset(
    {
        EncryptionKeyAlgorithm.AES_128_GCM,
        EncryptionKeyAlgorithm.AES_192_GCM,
        EncryptionKeyAlgorithm.AES_256_GCM,
        EncryptionKeyAlgorithm.CHACHA20_POLY1305,
    }
)
_RSA_ALGORITHMS = frozenset(
    {
        EncryptionKeyAlgorithm.RSA_2048,
        EncryptionKeyAlgorithm.RSA_3072,
        EncryptionKeyAlgorithm.RSA_4096,
    }
)
# The algorithm a pipeline step's key must be, per key reference field.
_STEP_KEY_ALGORITHMS: dict[str, frozenset[EncryptionKeyAlgorithm]] = {
    "aes_gcm:key_ref": frozenset(
        {
            EncryptionKeyAlgorithm.AES_128_GCM,
            EncryptionKeyAlgorithm.AES_192_GCM,
            EncryptionKeyAlgorithm.AES_256_GCM,
        }
    ),
    "chacha20_poly1305:key_ref": frozenset({EncryptionKeyAlgorithm.CHACHA20_POLY1305}),
    "aes_cbc_hmac:encryption_key_ref": frozenset(
        {
            EncryptionKeyAlgorithm.AES_128_CBC,
            EncryptionKeyAlgorithm.AES_192_CBC,
            EncryptionKeyAlgorithm.AES_256_CBC,
        }
    ),
    "aes_cbc_hmac:mac_key_ref": frozenset({EncryptionKeyAlgorithm.HMAC_SHA256}),
    "xor:key_ref": frozenset({EncryptionKeyAlgorithm.XOR}),
}

# Everything `cryptography` raises for malformed or unsupported PEM / X.509 input. The
# x509 ones and UnsupportedAlgorithm derive from Exception, not ValueError, so they are
# named explicitly. Converting them to a domain error keeps raw key bytes out of the
# critical-exception traceback that non-domain errors would be logged with.
_CRYPTO_PARSE_ERRORS = (
    ValueError,
    TypeError,
    UnsupportedAlgorithm,
    x509.DuplicateExtension,
    x509.InvalidVersion,
    x509.UnsupportedGeneralNameType,
)


def _certificates_only(certificate_pem: bytes) -> bytes:
    # Re-encodes the certificate and any chain after it, and nothing else. The PEM may come
    # from a file that also holds the private key, and what is returned is made public.
    try:
        return b"".join(
            certificate.public_bytes(encoding=serialization.Encoding.PEM)
            for certificate in x509.load_pem_x509_certificates(certificate_pem)
        )
    except _CRYPTO_PARSE_ERRORS as exc:
        raise InvalidEncryptionKeyMaterialError(
            message=f"The certificate PEM is invalid: {exc}"
        ) from None


def _load_private_key(private_key_pem: bytes) -> PrivateKeyTypes:
    try:
        return serialization.load_pem_private_key(private_key_pem, password=None)
    except _CRYPTO_PARSE_ERRORS as exc:
        raise InvalidEncryptionKeyMaterialError(
            message=f"The private key PEM is invalid: {exc}"
        ) from None


def _pkcs8_pem(private_key: PrivateKeyTypes) -> bytes:
    return private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )


def _parse_certificate_info(certificate_pem: bytes) -> EncryptionTlsCertificateInfo:
    # Extracts the non-secret details of a PEM X.509 certificate for storage and events.
    try:
        certificate = x509.load_pem_x509_certificate(certificate_pem)
        try:
            san = certificate.extensions.get_extension_for_class(
                x509.SubjectAlternativeName
            ).value
            dns_names = tuple(san.get_values_for_type(x509.DNSName))
            ip_addresses = tuple(
                str(address) for address in san.get_values_for_type(x509.IPAddress)
            )
        except x509.ExtensionNotFound:
            dns_names = ()
            ip_addresses = ()
        try:
            is_ca = certificate.extensions.get_extension_for_class(
                x509.BasicConstraints
            ).value.ca
        except x509.ExtensionNotFound:
            is_ca = False
        return EncryptionTlsCertificateInfo(
            subject=certificate.subject.rfc4514_string(),
            issuer=certificate.issuer.rfc4514_string(),
            san_dns_names=dns_names,
            san_ip_addresses=ip_addresses,
            not_valid_before=certificate.not_valid_before_utc,
            not_valid_after=certificate.not_valid_after_utc,
            fingerprint_sha256=certificate.fingerprint(hashes.SHA256()).hex(),
            is_ca=is_ca,
        )
    except _CRYPTO_PARSE_ERRORS as exc:
        raise InvalidEncryptionKeyMaterialError(
            message=f"The certificate could not be parsed: {exc}"
        ) from None


def _raw_public_key(algorithm: EncryptionKeyAlgorithm, private_key: bytes) -> bytes:
    # Derives the raw public key of an X25519 or Ed25519 raw private key.
    try:
        if algorithm == EncryptionKeyAlgorithm.X25519:
            private = x25519.X25519PrivateKey.from_private_bytes(private_key)
        else:
            private = ed25519.Ed25519PrivateKey.from_private_bytes(private_key)
    except _CRYPTO_PARSE_ERRORS as exc:
        raise InvalidEncryptionKeyMaterialError(
            message=f"The {algorithm} private key is invalid: {exc}"
        ) from None
    return private.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )


def _public_key_der(public_key_pem: bytes) -> bytes:
    # Canonical DER SubjectPublicKeyInfo bytes, so two encodings of the same public key
    # compare equal regardless of PEM framing or line endings.
    try:
        public_key = serialization.load_pem_public_key(public_key_pem)
    except _CRYPTO_PARSE_ERRORS as exc:
        raise InvalidEncryptionKeyMaterialError(
            message=f"The public key PEM is invalid: {exc}"
        ) from None
    return public_key.public_bytes(
        encoding=serialization.Encoding.DER,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )


def _load_rsa_private_key(
    algorithm: EncryptionKeyAlgorithm, private_key_pem: bytes
) -> rsa.RSAPrivateKey:
    # Loads an RSA PEM private key and checks its modulus size.
    private = _load_private_key(private_key_pem=private_key_pem)
    if not isinstance(private, rsa.RSAPrivateKey):
        raise InvalidEncryptionKeyMaterialError(
            message="The private key is not an RSA private key."
        )
    expected_bits = rsa_modulus_bits(algorithm)
    if private.key_size != expected_bits:
        raise InvalidEncryptionKeyMaterialError(
            message=(
                f"The RSA key is {private.key_size} bits, but {algorithm} requires "
                f"{expected_bits} bits."
            )
        )
    return private


# Refuses what could not be stored, or sent in an event afterwards.
def _validate_metadata(
    description: str | None, data: dict[str, JsonValue] | None, data_field: str
) -> None:
    # PostgreSQL refuses NUL in a text column.
    if description is not None and (
        "\x00" in description or re.search(r"[\ud800-\udfff]", description)
    ):
        raise InvalidEncryptionMetadataError(field_name="description")
    try:
        json.dumps(data, allow_nan=False, ensure_ascii=False).encode("utf-8")
    except TypeError, ValueError:
        raise InvalidEncryptionMetadataError(field_name=data_field) from None


class EncryptionService(EncryptionServiceProtocol):
    def __init__(
        self,
        events_service: EventsService,
        encryption_database: EncryptionDatabase,
    ) -> None:
        self._events_service = events_service
        self._encryption_database = encryption_database
        self._logger = logger.bind(
            logger_name=str(self), logger_type=LoggerType.SERVICE_LOGGER
        )
        self._logger.debug("Started {}", self)

    def __str__(self) -> str:
        return "Encryption Service"

    def __repr__(self) -> str:
        return "EncryptionService()"

    # Converts a database failure into the service's own error at the call.
    async def _run_database_operation[T](
        self, operation: str, coro: Coroutine[Any, Any, T]
    ) -> T:
        try:
            return await coro
        except BaseDatabaseError as exc:
            raise EncryptionDatabaseError(
                operation=operation, underlying_error=exc.message
            ) from exc

    def _emit(self, event_type: EventType, message: str, data: JsonValue) -> None:
        run_async_background_task(
            coroutine=self._events_service.trigger(
                event_type=event_type, message=message, data=data
            )
        )

    @staticmethod
    def _validate_key_name(name: str) -> None:
        if not is_valid_encryption_name(name):
            raise InvalidEncryptionKeyNameError(
                name=name, max_length=ENCRYPTION_NAME_MAX_LENGTH
            )

    @staticmethod
    def _validate_profile_name(name: str) -> None:
        if not is_valid_encryption_name(name):
            raise InvalidEncryptionProfileNameError(
                name=name, max_length=ENCRYPTION_NAME_MAX_LENGTH
            )

    async def _require_key(self, key_id: str | uuid.UUID) -> EncryptionKey:
        key = await self._run_database_operation(
            operation="retrieve the encryption key",
            coro=self._encryption_database.find_key(key_id=key_id),
        )
        if key is None:
            raise EncryptionKeyNotFoundError(identifier=str(key_id))
        return key

    async def _require_key_secret(self, key_id: str | uuid.UUID) -> EncryptionKeySecret:
        secret = await self._run_database_operation(
            operation="retrieve the encryption key",
            coro=self._encryption_database.find_key_secret(key_id=key_id),
        )
        if secret is None:
            raise EncryptionKeyNotFoundError(identifier=str(key_id))
        return secret

    # --- Key creation and import ---------------------------------------------------

    @log_and_propagate_error_on_service_method
    async def create_symmetric_key(
        self,
        name: str,
        algorithm: EncryptionKeyAlgorithm,
        length: int | None = None,
        description: str = "",
        key_data: dict[str, JsonValue] | None = None,
    ) -> EncryptionKey:
        self._validate_key_name(name=name)
        _validate_metadata(
            description=description, data=key_data, data_field="key_data"
        )
        self._require_symmetric(algorithm=algorithm)
        secret_bytes = self._generate_symmetric(algorithm=algorithm, length=length)
        return await self._store_key(
            name=name,
            description=description,
            kind=EncryptionKeyKind.SYMMETRIC,
            algorithm=algorithm,
            secret_material=secret_bytes,
            public_material=None,
            issuer_key_id=None,
            certificate_info=None,
            key_data=key_data,
        )

    @log_and_propagate_error_on_service_method
    async def import_symmetric_key(
        self,
        name: str,
        algorithm: EncryptionKeyAlgorithm,
        secret_bytes: bytes,
        description: str = "",
        key_data: dict[str, JsonValue] | None = None,
    ) -> EncryptionKey:
        self._validate_key_name(name=name)
        _validate_metadata(
            description=description, data=key_data, data_field="key_data"
        )
        self._require_symmetric(algorithm=algorithm)
        self._validate_symmetric_length(algorithm=algorithm, length=len(secret_bytes))
        return await self._store_key(
            name=name,
            description=description,
            kind=EncryptionKeyKind.SYMMETRIC,
            algorithm=algorithm,
            secret_material=secret_bytes,
            public_material=None,
            issuer_key_id=None,
            certificate_info=None,
            key_data=key_data,
        )

    @log_and_propagate_error_on_service_method
    async def create_keypair(
        self,
        name: str,
        algorithm: EncryptionKeyAlgorithm,
        description: str = "",
        key_data: dict[str, JsonValue] | None = None,
    ) -> EncryptionKey:
        self._validate_key_name(name=name)
        _validate_metadata(
            description=description, data=key_data, data_field="key_data"
        )
        if algorithm_kind(algorithm) != EncryptionKeyKind.ASYMMETRIC:
            raise EncryptionKeyAlgorithmMismatchError(
                message=f"{algorithm} is not an asymmetric keypair algorithm."
            )
        if algorithm == EncryptionKeyAlgorithm.X25519:
            keypair = generate_x25519_keypair()
        elif algorithm == EncryptionKeyAlgorithm.ED25519:
            keypair = generate_ed25519_keypair()
        else:
            key_size = rsa_modulus_bits(algorithm)
            assert key_size is not None
            keypair = await asyncio.to_thread(generate_rsa_keypair, key_size=key_size)
        return await self._store_key(
            name=name,
            description=description,
            kind=EncryptionKeyKind.ASYMMETRIC,
            algorithm=algorithm,
            secret_material=keypair.private_key,
            public_material=keypair.public_key,
            issuer_key_id=None,
            certificate_info=None,
            key_data=key_data,
        )

    @log_and_propagate_error_on_service_method
    async def import_keypair(
        self,
        name: str,
        algorithm: EncryptionKeyAlgorithm,
        private_key: bytes,
        public_key: bytes | None = None,
        description: str = "",
        key_data: dict[str, JsonValue] | None = None,
    ) -> EncryptionKey:
        self._validate_key_name(name=name)
        _validate_metadata(
            description=description, data=key_data, data_field="key_data"
        )
        if algorithm_kind(algorithm) != EncryptionKeyKind.ASYMMETRIC:
            raise EncryptionKeyAlgorithmMismatchError(
                message=f"{algorithm} is not an asymmetric keypair algorithm."
            )
        if algorithm in _RSA_ALGORITHMS:
            rsa_private_key = _load_rsa_private_key(
                algorithm=algorithm, private_key_pem=private_key
            )
            secret_material = _pkcs8_pem(private_key=rsa_private_key)
            derived_public = rsa_private_key.public_key().public_bytes(
                encoding=serialization.Encoding.PEM,
                format=serialization.PublicFormat.SubjectPublicKeyInfo,
            )
            # Compare parsed DER, so a mathematically identical key in different PEM
            # framing or line endings is accepted.
            mismatched = public_key is not None and _public_key_der(
                public_key
            ) != _public_key_der(derived_public)
        else:
            secret_material = private_key
            derived_public = _raw_public_key(
                algorithm=algorithm, private_key=private_key
            )
            # Raw 32-byte keys have one canonical encoding, so bytes compare exactly.
            mismatched = public_key is not None and public_key != derived_public
        if mismatched:
            raise InvalidEncryptionKeyMaterialError(
                message="The supplied public key does not match the private key."
            )
        return await self._store_key(
            name=name,
            description=description,
            kind=EncryptionKeyKind.ASYMMETRIC,
            algorithm=algorithm,
            secret_material=secret_material,
            public_material=derived_public,
            issuer_key_id=None,
            certificate_info=None,
            key_data=key_data,
        )

    @log_and_propagate_error_on_service_method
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
        self._validate_key_name(name=name)
        _validate_metadata(
            description=description, data=key_data, data_field="key_data"
        )
        algorithm = (
            EncryptionKeyAlgorithm.TLS_ECDSA
            if key_type == "ecdsa"
            else EncryptionKeyAlgorithm.TLS_RSA
        )
        stored_issuer_key_id: uuid.UUID | None = None
        if issuer_key_id is None:
            bundle = await asyncio.to_thread(
                generate_self_signed_tls_certificate,
                common_name=common_name,
                san_dns_names=san_dns_names,
                san_ip_addresses=san_ip_addresses,
                validity_days=validity_days,
                key_type=key_type,
                rsa_key_size=rsa_key_size,
                is_ca=is_ca,
            )
        else:
            if is_ca:
                raise InvalidEncryptionKeyMaterialError(
                    message="A CA-signed leaf certificate cannot itself be a CA."
                )
            issuer = await self._require_key_secret(key_id=issuer_key_id)
            if issuer.kind != EncryptionKeyKind.TLS_CERTIFICATE:
                raise EncryptionKeyAlgorithmMismatchError(
                    message=f"Issuer key '{issuer_key_id}' is not a TLS certificate."
                )
            assert issuer.public_material is not None
            issuer_info = _parse_certificate_info(
                certificate_pem=issuer.public_material
            )
            if not issuer_info.is_ca:
                raise EncryptionKeyAlgorithmMismatchError(
                    message=(
                        f"Issuer key '{issuer_key_id}' is not a Certificate Authority."
                    )
                )
            bundle = await asyncio.to_thread(
                generate_signed_tls_certificate,
                common_name=common_name,
                ca_certificate_pem=issuer.public_material,
                ca_private_key_pem=issuer.secret_bytes,
                san_dns_names=san_dns_names,
                san_ip_addresses=san_ip_addresses,
                validity_days=validity_days,
                key_type=key_type,
                rsa_key_size=rsa_key_size,
            )
            stored_issuer_key_id = issuer.key_id
        certificate_info = _parse_certificate_info(
            certificate_pem=bundle.certificate_pem
        )
        return await self._store_key(
            name=name,
            description=description,
            kind=EncryptionKeyKind.TLS_CERTIFICATE,
            algorithm=algorithm,
            secret_material=bundle.private_key_pem,
            public_material=bundle.certificate_pem,
            issuer_key_id=stored_issuer_key_id,
            certificate_info=certificate_info,
            key_data=key_data,
        )

    @log_and_propagate_error_on_service_method
    async def import_tls_certificate(
        self,
        name: str,
        certificate_pem: bytes,
        private_key_pem: bytes,
        description: str = "",
        key_data: dict[str, JsonValue] | None = None,
    ) -> EncryptionKey:
        self._validate_key_name(name=name)
        _validate_metadata(
            description=description, data=key_data, data_field="key_data"
        )
        public_material = _certificates_only(certificate_pem=certificate_pem)
        private_key = _load_private_key(private_key_pem=private_key_pem)
        algorithm = self._infer_tls_algorithm(
            certificate_pem=public_material, private_key=private_key
        )
        certificate_info = _parse_certificate_info(certificate_pem=public_material)
        return await self._store_key(
            name=name,
            description=description,
            kind=EncryptionKeyKind.TLS_CERTIFICATE,
            algorithm=algorithm,
            secret_material=_pkcs8_pem(private_key=private_key),
            public_material=public_material,
            issuer_key_id=None,
            certificate_info=certificate_info,
            key_data=key_data,
        )

    # --- Key reads -----------------------------------------------------------------

    @log_and_propagate_error_on_service_method
    async def get_key(self, key_id: str | uuid.UUID) -> EncryptionKey:
        return await self._require_key(key_id=key_id)

    @log_and_propagate_error_on_service_method
    async def find_key(self, key_id: str | uuid.UUID) -> EncryptionKey | None:
        return await self._run_database_operation(
            operation="retrieve the encryption key",
            coro=self._encryption_database.find_key(key_id=key_id),
        )

    @log_and_propagate_error_on_service_method
    async def get_key_by_name(self, name: str) -> EncryptionKey:
        key = await self.find_key_by_name(name=name)
        if key is None:
            raise EncryptionKeyNotFoundError(identifier=name)
        return key

    @log_and_propagate_error_on_service_method
    async def find_key_by_name(self, name: str) -> EncryptionKey | None:
        if not is_valid_encryption_name(name):
            return None
        return await self._run_database_operation(
            operation="retrieve the encryption key",
            coro=self._encryption_database.find_key_by_name(name=name),
        )

    @log_and_propagate_error_on_service_method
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
        check_page(limit=limit, offset=offset)
        return await self._run_database_operation(
            operation="retrieve the encryption keys",
            coro=self._encryption_database.get_all_keys(
                kind=kind,
                algorithm=algorithm,
                ids=None if ids is None else parse_uuids(values=ids),
                id_prefix=id_prefix,
                search=search,
                sort=sort,
                limit=limit,
                offset=offset,
            ),
        )

    @log_and_propagate_error_on_service_method
    async def get_key_secret(self, key_id: str | uuid.UUID) -> EncryptionKeySecret:
        return await self._require_key_secret(key_id=key_id)

    @log_and_propagate_error_on_service_method
    async def update_key(
        self,
        key_id: str | uuid.UUID,
        name: str | None = None,
        description: str | None = None,
        key_data: dict[str, JsonValue] | None = None,
    ) -> EncryptionKey:
        if name is not None:
            self._validate_key_name(name=name)
        _validate_metadata(
            description=description, data=key_data, data_field="key_data"
        )
        current = await self._require_key(key_id=key_id)
        # Only the fields that differ from the stored key are written, so re-submitting
        # the key's own values is a no-op that neither bumps `datetime_updated` nor
        # emits an event.
        name_change = name if name is not None and name != current.name else None
        description_change = (
            description
            if description is not None and description != current.description
            else None
        )
        key_data_change = (
            key_data if key_data is not None and key_data != current.key_data else None
        )
        if (
            name_change is None
            and description_change is None
            and key_data_change is None
        ):
            return current
        try:
            updated = await self._run_database_operation(
                operation="update the encryption key",
                coro=self._encryption_database.update_key(
                    key_id=key_id,
                    name=name_change,
                    description=description_change,
                    key_data=key_data_change,
                ),
            )
        except EncryptionDatabaseError as exc:
            if name_change is not None and isinstance(
                exc.__cause__, DatabaseIntegrityError
            ):
                raise EncryptionKeyNameAlreadyExistsError(name=name_change) from None
            raise
        if updated is None:
            raise EncryptionKeyNotFoundError(identifier=str(key_id))
        self._emit(
            event_type=EventType.ENCRYPTION_KEY_UPDATED,
            message=f"Updated encryption key: {updated.key_id}",
            data={"key": updated.to_json()},
        )
        self._logger.info("Updated encryption key: {}", updated)
        return updated

    @log_and_propagate_error_on_service_method
    async def delete_key(self, key_id: str | uuid.UUID) -> None:
        key = await self._require_key(key_id=key_id)
        result = await self._run_database_operation(
            operation="delete the encryption key",
            coro=self._encryption_database.delete_key(key_id=key.key_id),
        )
        if result == KeyDeletionResult.NOT_FOUND:
            raise EncryptionKeyNotFoundError(identifier=str(key_id))
        if result == KeyDeletionResult.IN_USE:
            raise EncryptionKeyInUseError(identifier=str(key))
        self._emit(
            event_type=EventType.ENCRYPTION_KEY_DELETED,
            message=f"Deleted encryption key: {key.key_id}",
            data={"key": key.to_json()},
        )
        self._logger.info("Deleted encryption key: {}", key)

    # --- Profiles ------------------------------------------------------------------

    @log_and_propagate_error_on_service_method
    async def create_profile(
        self,
        name: str,
        spec: PipelineSpecModel,
        description: str = "",
        profile_data: dict[str, JsonValue] | None = None,
    ) -> EncryptionProfile:
        self._validate_profile_name(name=name)
        _validate_metadata(
            description=description, data=profile_data, data_field="profile_data"
        )
        normalized_spec = await self._normalize_spec(spec=spec)
        try:
            profile = await self._run_database_operation(
                operation="create the encryption profile",
                coro=self._encryption_database.create_profile(
                    name=name,
                    description=description,
                    spec=normalized_spec,
                    profile_data=profile_data if profile_data is not None else {},
                ),
            )
        except EncryptionDatabaseError as exc:
            self._raise_profile_write_error(name=name, exc=exc)
        self._emit(
            event_type=EventType.ENCRYPTION_PROFILE_CREATED,
            message=f"Created encryption profile: {profile.profile_id}",
            data={"profile": profile.to_json()},
        )
        self._logger.info("Created encryption profile: {}", profile)
        return profile

    @log_and_propagate_error_on_service_method
    async def get_profile(self, profile_id: str | uuid.UUID) -> EncryptionProfile:
        profile = await self.find_profile(profile_id=profile_id)
        if profile is None:
            raise EncryptionProfileNotFoundError(identifier=str(profile_id))
        return profile

    @log_and_propagate_error_on_service_method
    async def find_profile(
        self, profile_id: str | uuid.UUID
    ) -> EncryptionProfile | None:
        return await self._run_database_operation(
            operation="retrieve the encryption profile",
            coro=self._encryption_database.find_profile(profile_id=profile_id),
        )

    @log_and_propagate_error_on_service_method
    async def get_profile_by_name(self, name: str) -> EncryptionProfile:
        profile = await self.find_profile_by_name(name=name)
        if profile is None:
            raise EncryptionProfileNotFoundError(identifier=name)
        return profile

    @log_and_propagate_error_on_service_method
    async def find_profile_by_name(self, name: str) -> EncryptionProfile | None:
        if not is_valid_encryption_name(name):
            return None
        return await self._run_database_operation(
            operation="retrieve the encryption profile",
            coro=self._encryption_database.find_profile_by_name(name=name),
        )

    @log_and_propagate_error_on_service_method
    async def get_all_profiles(
        self,
        ids: Collection[str | uuid.UUID] | None = None,
        id_prefix: str | None = None,
        search: str | None = None,
        sort: EncryptionProfileSort = "datetime_created",
        limit: int | None = None,
        offset: int | None = None,
    ) -> list[EncryptionProfile]:
        check_page(limit=limit, offset=offset)
        return await self._run_database_operation(
            operation="retrieve the encryption profiles",
            coro=self._encryption_database.get_all_profiles(
                ids=None if ids is None else parse_uuids(values=ids),
                id_prefix=id_prefix,
                search=search,
                sort=sort,
                limit=limit,
                offset=offset,
            ),
        )

    @log_and_propagate_error_on_service_method
    async def update_profile(
        self,
        profile_id: str | uuid.UUID,
        name: str | None = None,
        spec: PipelineSpecModel | None = None,
        description: str | None = None,
        profile_data: dict[str, JsonValue] | None = None,
    ) -> EncryptionProfile:
        if name is not None:
            self._validate_profile_name(name=name)
        _validate_metadata(
            description=description, data=profile_data, data_field="profile_data"
        )
        current = await self.get_profile(profile_id=profile_id)
        normalized_spec = (
            await self._normalize_spec(spec=spec) if spec is not None else None
        )
        # Only the fields that differ from the stored profile are written, so
        # re-submitting the profile's own values is a no-op that neither bumps
        # `datetime_updated` nor emits an event.
        name_change = name if name is not None and name != current.name else None
        description_change = (
            description
            if description is not None and description != current.description
            else None
        )
        profile_data_change = (
            profile_data
            if profile_data is not None and profile_data != current.profile_data
            else None
        )
        spec_change = (
            normalized_spec
            if normalized_spec is not None
            and normalized_spec.model_dump(mode="json")
            != current.spec.model_dump(mode="json")
            else None
        )
        if (
            name_change is None
            and description_change is None
            and profile_data_change is None
            and spec_change is None
        ):
            return current
        try:
            updated = await self._run_database_operation(
                operation="update the encryption profile",
                coro=self._encryption_database.update_profile(
                    profile_id=profile_id,
                    name=name_change,
                    description=description_change,
                    spec=spec_change,
                    profile_data=profile_data_change,
                ),
            )
        except EncryptionDatabaseError as exc:
            self._raise_profile_write_error(name=name_change, exc=exc)
        if updated is None:
            raise EncryptionProfileNotFoundError(identifier=str(profile_id))
        self._emit(
            event_type=EventType.ENCRYPTION_PROFILE_UPDATED,
            message=f"Updated encryption profile: {updated.profile_id}",
            data={"profile": updated.to_json()},
        )
        self._logger.info("Updated encryption profile: {}", updated)
        return updated

    @log_and_propagate_error_on_service_method
    async def delete_profile(self, profile_id: str | uuid.UUID) -> None:
        profile = await self.get_profile(profile_id=profile_id)
        deleted = await self._run_database_operation(
            operation="delete the encryption profile",
            coro=self._encryption_database.delete_profile(
                profile_id=profile.profile_id
            ),
        )
        if not deleted:
            raise EncryptionProfileNotFoundError(identifier=str(profile_id))
        self._emit(
            event_type=EventType.ENCRYPTION_PROFILE_DELETED,
            message=f"Deleted encryption profile: {profile.profile_id}",
            data={"profile": profile.to_json()},
        )
        self._logger.info("Deleted encryption profile: {}", profile)

    @log_and_propagate_error_on_service_method
    async def resolve_pipeline(self, profile_id: str | uuid.UUID) -> TransformPipeline:
        loaded = await self._run_database_operation(
            operation="retrieve the encryption profile",
            coro=self._encryption_database.find_profile_with_key_secrets(
                profile_id=profile_id
            ),
        )
        if loaded is None:
            raise EncryptionProfileNotFoundError(identifier=str(profile_id))
        profile, secrets = loaded
        return profile.spec.build_pipeline(
            resolve_key=lambda key_ref: secrets[key_ref].secret_bytes
        )

    # --- Core operations -----------------------------------------------------------

    @log_and_propagate_error_on_service_method
    async def encrypt(
        self, key_id: str | uuid.UUID, plaintext: bytes, aad: bytes = b""
    ) -> bytes:
        secret = await self._require_key_secret(key_id=key_id)
        algorithm = secret.algorithm
        if algorithm in _RSA_ALGORITHMS:
            self._reject_aad(algorithm=algorithm, aad=aad)
            assert secret.public_material is not None
            return rsa_oaep_encrypt(
                public_key_pem=secret.public_material, plaintext=plaintext
            )
        if algorithm == EncryptionKeyAlgorithm.XOR:
            self._reject_aad(algorithm=algorithm, aad=aad)
            return XorTransform(key=secret.secret_bytes).forward(plaintext)
        if algorithm in _AEAD_ALGORITHMS:
            return self._aead_transform(secret=secret).forward(data=plaintext, aad=aad)
        raise EncryptionKeyAlgorithmMismatchError(
            message=f"{algorithm} keys cannot encrypt."
        )

    @log_and_propagate_error_on_service_method
    async def decrypt(
        self, key_id: str | uuid.UUID, ciphertext: bytes, aad: bytes = b""
    ) -> bytes:
        secret = await self._require_key_secret(key_id=key_id)
        algorithm = secret.algorithm
        if algorithm in _RSA_ALGORITHMS:
            self._reject_aad(algorithm=algorithm, aad=aad)
            return rsa_oaep_decrypt(
                private_key_pem=secret.secret_bytes, ciphertext=ciphertext
            )
        if algorithm == EncryptionKeyAlgorithm.XOR:
            self._reject_aad(algorithm=algorithm, aad=aad)
            return XorTransform(key=secret.secret_bytes).reverse(ciphertext)
        if algorithm in _AEAD_ALGORITHMS:
            return self._aead_transform(secret=secret).reverse(data=ciphertext, aad=aad)
        raise EncryptionKeyAlgorithmMismatchError(
            message=f"{algorithm} keys cannot decrypt."
        )

    @log_and_propagate_error_on_service_method
    async def pack(
        self, profile_id: str | uuid.UUID, data: bytes, aad: bytes = b""
    ) -> bytes:
        pipeline = await self.resolve_pipeline(profile_id=profile_id)
        return pipeline.pack(data=data, aad=aad)

    @log_and_propagate_error_on_service_method
    async def unpack(
        self, profile_id: str | uuid.UUID, data: bytes, aad: bytes = b""
    ) -> bytes:
        pipeline = await self.resolve_pipeline(profile_id=profile_id)
        return pipeline.unpack(data=data, aad=aad)

    @log_and_propagate_error_on_service_method
    async def sign(self, key_id: str | uuid.UUID, data: bytes) -> bytes:
        secret = await self._require_key_secret(key_id=key_id)
        if secret.algorithm != EncryptionKeyAlgorithm.ED25519:
            raise EncryptionKeyAlgorithmMismatchError(
                message=f"{secret.algorithm} keys cannot sign."
            )
        return ed25519_sign(private_key=secret.secret_bytes, data=data)

    @log_and_propagate_error_on_service_method
    async def verify(
        self, key_id: str | uuid.UUID, data: bytes, signature: bytes
    ) -> None:
        secret = await self._require_key_secret(key_id=key_id)
        if secret.algorithm != EncryptionKeyAlgorithm.ED25519:
            raise EncryptionKeyAlgorithmMismatchError(
                message=f"{secret.algorithm} keys cannot verify signatures."
            )
        assert secret.public_material is not None
        ed25519_verify(
            public_key=secret.public_material, data=data, signature=signature
        )

    @log_and_propagate_error_on_service_method
    async def derive_session_key(
        self,
        key_id: str | uuid.UUID,
        peer_public_key: bytes,
        length: int = 32,
        salt: bytes | None = None,
        info: bytes = b"",
    ) -> bytes:
        secret = await self._require_key_secret(key_id=key_id)
        if secret.algorithm != EncryptionKeyAlgorithm.X25519:
            raise EncryptionKeyAlgorithmMismatchError(
                message=f"{secret.algorithm} keys cannot derive a session key."
            )
        return x25519_derive_key(
            private_key=secret.secret_bytes,
            peer_public_key=peer_public_key,
            length=length,
            salt=salt,
            info=info,
        )

    # --- Private helpers -----------------------------------------------------------

    @staticmethod
    def _require_symmetric(algorithm: EncryptionKeyAlgorithm) -> None:
        if algorithm_kind(algorithm) != EncryptionKeyKind.SYMMETRIC:
            raise EncryptionKeyAlgorithmMismatchError(
                message=f"{algorithm} is not a symmetric key algorithm."
            )

    @staticmethod
    def _validate_symmetric_length(
        algorithm: EncryptionKeyAlgorithm, length: int
    ) -> None:
        fixed = symmetric_fixed_length(algorithm)
        if fixed is not None:
            if length != fixed:
                raise InvalidEncryptionKeyMaterialError(
                    message=f"{algorithm} keys must be exactly {fixed} bytes."
                )
            return
        variable = symmetric_variable_length(algorithm)
        if variable is not None and length < variable[0]:
            raise InvalidEncryptionKeyMaterialError(
                message=f"{algorithm} keys must be at least {variable[0]} bytes."
            )

    def _generate_symmetric(
        self, algorithm: EncryptionKeyAlgorithm, length: int | None
    ) -> bytes:
        fixed = symmetric_fixed_length(algorithm)
        if fixed is not None:
            if length is not None and length != fixed:
                raise InvalidEncryptionKeyMaterialError(
                    message=f"{algorithm} keys must be exactly {fixed} bytes."
                )
            return generate_symmetric_key(length=fixed)
        variable = symmetric_variable_length(algorithm)
        assert variable is not None
        minimum, default = variable
        resolved = default if length is None else length
        if resolved < minimum:
            raise InvalidEncryptionKeyMaterialError(
                message=f"{algorithm} keys must be at least {minimum} bytes."
            )
        return generate_symmetric_key(length=resolved)

    @staticmethod
    def _infer_tls_algorithm(
        certificate_pem: bytes, private_key: PrivateKeyTypes
    ) -> EncryptionKeyAlgorithm:
        try:
            certificate = x509.load_pem_x509_certificate(certificate_pem)
            certificate_public = certificate.public_key().public_bytes(
                encoding=serialization.Encoding.DER,
                format=serialization.PublicFormat.SubjectPublicKeyInfo,
            )
        except _CRYPTO_PARSE_ERRORS as exc:
            raise InvalidEncryptionKeyMaterialError(
                message=f"The certificate PEM is invalid: {exc}"
            ) from None
        private_public = private_key.public_key().public_bytes(
            encoding=serialization.Encoding.DER,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        if certificate_public != private_public:
            raise InvalidEncryptionKeyMaterialError(
                message="The private key does not match the certificate."
            )
        if isinstance(private_key, ec.EllipticCurvePrivateKey):
            return EncryptionKeyAlgorithm.TLS_ECDSA
        if isinstance(private_key, rsa.RSAPrivateKey):
            if private_key.key_size < 2048:
                raise InvalidEncryptionKeyMaterialError(
                    message="RSA TLS keys must be at least 2048 bits."
                )
            return EncryptionKeyAlgorithm.TLS_RSA
        raise InvalidEncryptionKeyMaterialError(
            message="The TLS private key must be an ECDSA or RSA key."
        )

    @staticmethod
    def _reject_aad(algorithm: EncryptionKeyAlgorithm, aad: bytes) -> None:
        if aad:
            raise InvalidCryptoParameterError(
                message=(
                    f"{algorithm} is not authenticated encryption and cannot bind "
                    "associated data."
                )
            )

    @staticmethod
    def _aead_transform(
        secret: EncryptionKeySecret,
    ) -> AesGcmTransform | ChaCha20Poly1305Transform:
        if secret.algorithm == EncryptionKeyAlgorithm.CHACHA20_POLY1305:
            return ChaCha20Poly1305Transform(key=secret.secret_bytes)
        return AesGcmTransform(key=secret.secret_bytes)

    async def _store_key(
        self,
        name: str,
        description: str,
        kind: EncryptionKeyKind,
        algorithm: EncryptionKeyAlgorithm,
        secret_material: bytes,
        public_material: bytes | None,
        issuer_key_id: uuid.UUID | None,
        certificate_info: EncryptionTlsCertificateInfo | None,
        key_data: dict[str, JsonValue] | None,
    ) -> EncryptionKey:
        try:
            key = await self._run_database_operation(
                operation="store the encryption key",
                coro=self._encryption_database.create_key(
                    name=name,
                    description=description,
                    kind=kind,
                    algorithm=algorithm,
                    secret_material=secret_material,
                    public_material=public_material,
                    issuer_key_id=issuer_key_id,
                    certificate_info=(
                        certificate_info.to_json()
                        if certificate_info is not None
                        else None
                    ),
                    key_data=key_data if key_data is not None else {},
                ),
            )
        except EncryptionDatabaseError as exc:
            # The issuer CA was deleted between validation and this write.
            if isinstance(exc.__cause__, DatabaseReferenceNotFoundError):
                raise EncryptionKeyNotFoundError(
                    identifier=str(issuer_key_id)
                ) from None
            if isinstance(exc.__cause__, DatabaseIntegrityError):
                raise EncryptionKeyNameAlreadyExistsError(name=name) from None
            raise
        self._emit(
            event_type=EventType.ENCRYPTION_KEY_CREATED,
            message=f"Created encryption key: {key.key_id}",
            data={"key": key.to_json()},
        )
        self._logger.info("Created encryption key: {}", key)
        return key

    @staticmethod
    def _raise_profile_write_error(
        name: str | None, exc: EncryptionDatabaseError
    ) -> NoReturn:
        # A missing referenced key becomes the key-not-found error; a unique-name
        # violation becomes the name-taken error; anything else re-raises the
        # infrastructure error untouched, keeping its original cause chain intact.
        cause = exc.__cause__
        if isinstance(cause, DatabaseReferenceNotFoundError):
            assert cause.detail is not None
            raise EncryptionKeyNotFoundError(
                identifier=str(cause.detail["key_id"])
            ) from None
        if name is not None and isinstance(cause, DatabaseIntegrityError):
            raise EncryptionProfileNameAlreadyExistsError(name=name) from None
        raise exc

    async def _normalize_spec(self, spec: PipelineSpecModel) -> PipelineSpecModel:
        # Resolves every key reference (by ID or name) to its canonical key ID, checking
        # that each key's algorithm matches the step that references it.
        normalized_steps = []
        for step in spec.steps:
            if isinstance(step, AesGcmStepModel):
                normalized_steps.append(
                    step.model_copy(
                        update={
                            "key_ref": await self._resolve_step_key(
                                step_type="aes_gcm",
                                field="key_ref",
                                reference=step.key_ref,
                            )
                        }
                    )
                )
            elif isinstance(step, ChaCha20Poly1305StepModel):
                normalized_steps.append(
                    step.model_copy(
                        update={
                            "key_ref": await self._resolve_step_key(
                                step_type="chacha20_poly1305",
                                field="key_ref",
                                reference=step.key_ref,
                            )
                        }
                    )
                )
            elif isinstance(step, AesCbcHmacStepModel):
                normalized_steps.append(
                    step.model_copy(
                        update={
                            "encryption_key_ref": await self._resolve_step_key(
                                step_type="aes_cbc_hmac",
                                field="encryption_key_ref",
                                reference=step.encryption_key_ref,
                            ),
                            "mac_key_ref": await self._resolve_step_key(
                                step_type="aes_cbc_hmac",
                                field="mac_key_ref",
                                reference=step.mac_key_ref,
                            ),
                        }
                    )
                )
            elif isinstance(step, XorStepModel):
                normalized_steps.append(
                    step.model_copy(
                        update={
                            "key_ref": await self._resolve_step_key(
                                step_type="xor",
                                field="key_ref",
                                reference=step.key_ref,
                            )
                        }
                    )
                )
            else:
                normalized_steps.append(step)
        return PipelineSpecModel(steps=normalized_steps)

    async def _resolve_step_key(
        self, step_type: str, field: str, reference: str
    ) -> str:
        allowed = _STEP_KEY_ALGORITHMS[f"{step_type}:{field}"]
        parsed = parse_uuid(value=reference)
        if parsed is not None:
            key = await self._run_database_operation(
                operation="retrieve the encryption key",
                coro=self._encryption_database.find_key(key_id=parsed),
            )
        else:
            key = await self.find_key_by_name(name=reference)
        if key is None:
            raise EncryptionKeyNotFoundError(identifier=reference)
        if key.algorithm not in allowed:
            raise EncryptionKeyAlgorithmMismatchError(
                message=(
                    f"Key '{reference}' is {key.algorithm}, but the {step_type} step's "
                    f"{field} requires one of {sorted(str(a) for a in allowed)}."
                ),
                detail={"key": reference, "algorithm": str(key.algorithm)},
            )
        return str(key.key_id)
