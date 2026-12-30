import base64
import unicodedata
import uuid
from dataclasses import dataclass
from datetime import datetime

from pydantic import JsonValue
from pydantic_core import to_jsonable_python

from consortium.api.models.enums import EncryptionKeyAlgorithm, EncryptionKeyKind
from consortium.framework.crypto import PipelineSpecModel

# The framework owns this limit, for its own identifiers, and the database sizes its
# `name` columns from it. A storage column width must never dictate a framework rule.
ENCRYPTION_NAME_MAX_LENGTH = 128

# Which kind each algorithm belongs to.
_ALGORITHM_KINDS: dict[EncryptionKeyAlgorithm, EncryptionKeyKind] = {
    EncryptionKeyAlgorithm.AES_128_GCM: EncryptionKeyKind.SYMMETRIC,
    EncryptionKeyAlgorithm.AES_192_GCM: EncryptionKeyKind.SYMMETRIC,
    EncryptionKeyAlgorithm.AES_256_GCM: EncryptionKeyKind.SYMMETRIC,
    EncryptionKeyAlgorithm.AES_128_CBC: EncryptionKeyKind.SYMMETRIC,
    EncryptionKeyAlgorithm.AES_192_CBC: EncryptionKeyKind.SYMMETRIC,
    EncryptionKeyAlgorithm.AES_256_CBC: EncryptionKeyKind.SYMMETRIC,
    EncryptionKeyAlgorithm.CHACHA20_POLY1305: EncryptionKeyKind.SYMMETRIC,
    EncryptionKeyAlgorithm.HMAC_SHA256: EncryptionKeyKind.SYMMETRIC,
    EncryptionKeyAlgorithm.XOR: EncryptionKeyKind.SYMMETRIC,
    EncryptionKeyAlgorithm.X25519: EncryptionKeyKind.ASYMMETRIC,
    EncryptionKeyAlgorithm.ED25519: EncryptionKeyKind.ASYMMETRIC,
    EncryptionKeyAlgorithm.RSA_2048: EncryptionKeyKind.ASYMMETRIC,
    EncryptionKeyAlgorithm.RSA_3072: EncryptionKeyKind.ASYMMETRIC,
    EncryptionKeyAlgorithm.RSA_4096: EncryptionKeyKind.ASYMMETRIC,
    EncryptionKeyAlgorithm.TLS_ECDSA: EncryptionKeyKind.TLS_CERTIFICATE,
    EncryptionKeyAlgorithm.TLS_RSA: EncryptionKeyKind.TLS_CERTIFICATE,
}

# Symmetric algorithms whose key material is exactly this many bytes.
_SYMMETRIC_FIXED_LENGTHS: dict[EncryptionKeyAlgorithm, int] = {
    EncryptionKeyAlgorithm.AES_128_GCM: 16,
    EncryptionKeyAlgorithm.AES_128_CBC: 16,
    EncryptionKeyAlgorithm.AES_192_GCM: 24,
    EncryptionKeyAlgorithm.AES_192_CBC: 24,
    EncryptionKeyAlgorithm.AES_256_GCM: 32,
    EncryptionKeyAlgorithm.AES_256_CBC: 32,
    EncryptionKeyAlgorithm.CHACHA20_POLY1305: 32,
}

# Symmetric algorithms whose key material is variable-length, with a minimum and the
# length a freshly generated key defaults to.
_SYMMETRIC_VARIABLE_LENGTHS: dict[EncryptionKeyAlgorithm, tuple[int, int]] = {
    EncryptionKeyAlgorithm.HMAC_SHA256: (16, 32),
    EncryptionKeyAlgorithm.XOR: (1, 32),
}

# RSA algorithms and their exact modulus size in bits.
_RSA_MODULUS_BITS: dict[EncryptionKeyAlgorithm, int] = {
    EncryptionKeyAlgorithm.RSA_2048: 2048,
    EncryptionKeyAlgorithm.RSA_3072: 3072,
    EncryptionKeyAlgorithm.RSA_4096: 4096,
}


def algorithm_kind(algorithm: EncryptionKeyAlgorithm) -> EncryptionKeyKind:
    return _ALGORITHM_KINDS[algorithm]


def symmetric_fixed_length(algorithm: EncryptionKeyAlgorithm) -> int | None:
    return _SYMMETRIC_FIXED_LENGTHS.get(algorithm)


def symmetric_variable_length(
    algorithm: EncryptionKeyAlgorithm,
) -> tuple[int, int] | None:
    return _SYMMETRIC_VARIABLE_LENGTHS.get(algorithm)


def rsa_modulus_bits(algorithm: EncryptionKeyAlgorithm) -> int | None:
    return _RSA_MODULUS_BITS.get(algorithm)


def is_valid_encryption_name(name: str) -> bool:
    """Whether `name` may name an encryption key or profile.

    A valid name is a non-empty string with no leading or trailing whitespace and no
    control characters or unpaired surrogates, at most `ENCRYPTION_NAME_MAX_LENGTH`
    characters, that does not parse as a UUID (so a pipeline's key reference is never
    ambiguous between a name and a key ID).
    """
    if not name:
        return False
    if len(name) > ENCRYPTION_NAME_MAX_LENGTH:
        return False
    if name != name.strip():
        return False
    if any(unicodedata.category(character) == "Cc" for character in name):
        return False
    # Half of a surrogate pair passes for a string, but it cannot be encoded.
    if any(0xD800 <= ord(character) <= 0xDFFF for character in name):
        return False
    try:
        uuid.UUID(name)
    except ValueError:
        return True
    return False


def _public_material_base64(public_material: bytes | None) -> str | None:
    if public_material is None:
        return None
    return base64.b64encode(public_material).decode("ascii")


@dataclass(frozen=True, slots=True)
class EncryptionTlsCertificateInfo:
    """Parsed, non-secret details of a managed X.509 TLS certificate."""

    subject: str
    issuer: str
    san_dns_names: tuple[str, ...]
    san_ip_addresses: tuple[str, ...]
    not_valid_before: datetime
    not_valid_after: datetime
    fingerprint_sha256: str
    is_ca: bool

    def to_json(self) -> dict[str, JsonValue]:
        """Serializes the certificate details to a JSON-compatible dictionary."""
        return {
            "subject": self.subject,
            "issuer": self.issuer,
            "san_dns_names": list(self.san_dns_names),
            "san_ip_addresses": list(self.san_ip_addresses),
            "not_valid_before": to_jsonable_python(self.not_valid_before),
            "not_valid_after": to_jsonable_python(self.not_valid_after),
            "fingerprint_sha256": self.fingerprint_sha256,
            "is_ca": self.is_ca,
        }


@dataclass(frozen=True, slots=True)
class EncryptionKey:
    """A managed encryption key's metadata, without any secret material.

    `public_material` holds the raw or PEM public key for an asymmetric key, the X.509
    certificate PEM for a TLS certificate, or `None` for a symmetric key. Secret bytes
    are never part of this object; fetch them explicitly as an `EncryptionKeySecret`.
    """

    key_id: uuid.UUID
    name: str
    description: str
    kind: EncryptionKeyKind
    algorithm: EncryptionKeyAlgorithm
    public_material: bytes | None
    issuer_key_id: uuid.UUID | None
    certificate_info: EncryptionTlsCertificateInfo | None
    key_data: dict[str, JsonValue]
    datetime_created: datetime
    datetime_updated: datetime

    def __str__(self) -> str:
        return f"'{self.name}' ({self.key_id})"

    def to_json(self) -> dict[str, JsonValue]:
        """Serializes the key metadata to a JSON-compatible dictionary.

        `public_material`, when present, is a standard Base64 string. No secret bytes
        are included.
        """
        return {
            "key_id": str(self.key_id),
            "name": self.name,
            "description": self.description,
            "kind": str(self.kind),
            "algorithm": str(self.algorithm),
            "public_material": _public_material_base64(
                public_material=self.public_material
            ),
            "issuer_key_id": (
                str(self.issuer_key_id) if self.issuer_key_id is not None else None
            ),
            "certificate_info": (
                self.certificate_info.to_json()
                if self.certificate_info is not None
                else None
            ),
            "key_data": to_jsonable_python(dict(self.key_data)),
            "datetime_created": to_jsonable_python(self.datetime_created),
            "datetime_updated": to_jsonable_python(self.datetime_updated),
        }


@dataclass(frozen=True, slots=True)
class EncryptionKeySecret:
    """A managed key's secret material, fetched explicitly.

    `secret_bytes` is the symmetric key, the raw X25519/Ed25519 private key, or the
    PKCS#8 PEM private key for an RSA key or TLS certificate. It is redacted from
    `repr()` so it never reaches a log or a traceback.
    """

    key_id: uuid.UUID
    name: str
    kind: EncryptionKeyKind
    algorithm: EncryptionKeyAlgorithm
    secret_bytes: bytes
    public_material: bytes | None

    def __repr__(self) -> str:
        return (
            f"EncryptionKeySecret(key_id={self.key_id!r}, name={self.name!r}, "
            f"kind={self.kind!r}, algorithm={self.algorithm!r}, "
            f"secret_bytes=<redacted {len(self.secret_bytes)} bytes>, "
            f"public_material={self.public_material!r})"
        )


@dataclass(frozen=True, slots=True)
class EncryptionProfile:
    """A named, reusable transform pipeline recipe bound to managed keys.

    `spec` stores every key reference as a canonical key ID string, so renaming a key
    never breaks a profile. `key_ids` lists the keys the spec references, sorted and
    unique.
    """

    profile_id: uuid.UUID
    name: str
    description: str
    spec: PipelineSpecModel
    key_ids: tuple[uuid.UUID, ...]
    profile_data: dict[str, JsonValue]
    datetime_created: datetime
    datetime_updated: datetime

    def __str__(self) -> str:
        return f"'{self.name}' ({self.profile_id})"

    def to_json(self) -> dict[str, JsonValue]:
        """Serializes the profile to a JSON-compatible dictionary."""
        return {
            "profile_id": str(self.profile_id),
            "name": self.name,
            "description": self.description,
            "spec": self.spec.model_dump(mode="json"),
            "key_ids": [str(key_id) for key_id in self.key_ids],
            "profile_data": to_jsonable_python(dict(self.profile_data)),
            "datetime_created": to_jsonable_python(self.datetime_created),
            "datetime_updated": to_jsonable_python(self.datetime_updated),
        }
