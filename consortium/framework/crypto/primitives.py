import datetime
import hashlib
import hmac
import ipaddress
import os
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Literal

from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed25519, padding, rsa, x25519
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from consortium.framework.framework_exceptions.crypto_framework_exceptions import (
    DecryptionError,
    InvalidCryptoParameterError,
    SignatureVerificationError,
)


class HashAlgorithm(StrEnum):
    """Supported cryptographic hash algorithms."""

    SHA256 = "sha256"
    SHA384 = "sha384"
    SHA512 = "sha512"
    BLAKE2B = "blake2b"


def _hashlib_constructor(algorithm: HashAlgorithm):
    if algorithm == HashAlgorithm.SHA256:
        return hashlib.sha256
    if algorithm == HashAlgorithm.SHA384:
        return hashlib.sha384
    if algorithm == HashAlgorithm.SHA512:
        return hashlib.sha512
    if algorithm == HashAlgorithm.BLAKE2B:
        return hashlib.blake2b
    raise InvalidCryptoParameterError(
        message=f"Unsupported hash algorithm: '{algorithm}'.",
    )


def _cryptography_hash_algorithm(algorithm: HashAlgorithm) -> hashes.HashAlgorithm:
    if algorithm == HashAlgorithm.SHA256:
        return hashes.SHA256()
    if algorithm == HashAlgorithm.SHA384:
        return hashes.SHA384()
    if algorithm == HashAlgorithm.SHA512:
        return hashes.SHA512()
    if algorithm == HashAlgorithm.BLAKE2B:
        return hashes.BLAKE2b(64)
    raise InvalidCryptoParameterError(
        message=f"Unsupported hash algorithm: '{algorithm}'.",
    )


def _validate_positive_int(value: int, parameter_name: str) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise InvalidCryptoParameterError(
            message=f"'{parameter_name}' must be a positive integer.",
        )


def _validate_bytes(value: bytes, parameter_name: str) -> None:
    if not isinstance(value, bytes):
        raise InvalidCryptoParameterError(
            message=f"'{parameter_name}' must be bytes.",
        )


def _generate_tls_private_key(
    key_type: Literal["ecdsa", "rsa"],
    rsa_key_size: int,
) -> ec.EllipticCurvePrivateKey | rsa.RSAPrivateKey:
    if key_type == "ecdsa":
        return ec.generate_private_key(ec.SECP256R1())
    if key_type == "rsa":
        _validate_positive_int(value=rsa_key_size, parameter_name="rsa_key_size")
        if rsa_key_size < 2048:
            raise InvalidCryptoParameterError(
                message="RSA key size must be at least 2048 bits.",
            )
        return rsa.generate_private_key(public_exponent=65537, key_size=rsa_key_size)
    raise InvalidCryptoParameterError(
        message=f"Unsupported TLS key type '{key_type}'. Expected 'ecdsa' or 'rsa'.",
    )


def _build_subject(common_name: str) -> x509.Name:
    if not isinstance(common_name, str) or not common_name.strip():
        raise InvalidCryptoParameterError(
            message="'common_name' must be a non-empty string.",
        )
    try:
        return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common_name)])
    except ValueError as exc:
        raise InvalidCryptoParameterError(
            message=f"Invalid common name: {exc}",
        ) from None


def _build_dns_name(dns_name: str) -> x509.DNSName:
    try:
        return x509.DNSName(dns_name)
    except ValueError as exc:
        raise InvalidCryptoParameterError(
            message=f"Invalid SAN DNS name '{dns_name}': {exc}",
        ) from None


def _get_validity_end(
    start: datetime.datetime, validity_days: int
) -> datetime.datetime:
    try:
        return start + datetime.timedelta(days=validity_days)
    except OverflowError:
        raise InvalidCryptoParameterError(
            message="'validity_days' reaches past the last date a certificate can have.",
        ) from None


# Both identifiers are needed for a chain to pass strict verification, which is what
# `ssl.create_default_context()` uses.
def _build_authority_key_identifier(
    ca_certificate: x509.Certificate,
    ca_public_key: rsa.RSAPublicKey | ec.EllipticCurvePublicKey,
) -> x509.AuthorityKeyIdentifier:
    try:
        subject_key_identifier = ca_certificate.extensions.get_extension_for_class(
            x509.SubjectKeyIdentifier
        ).value
    except x509.ExtensionNotFound:
        return x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_public_key)
    return x509.AuthorityKeyIdentifier.from_issuer_subject_key_identifier(
        subject_key_identifier
    )


def _can_sign_certificates(certificate: x509.Certificate) -> bool:
    try:
        extensions = certificate.extensions
    except ValueError as exc:
        raise InvalidCryptoParameterError(
            message=f"Invalid extensions in the CA certificate: {exc}",
        ) from None
    try:
        is_ca = extensions.get_extension_for_class(x509.BasicConstraints).value.ca
    except x509.ExtensionNotFound:
        return False
    # A certificate without a key usage may be used for everything.
    try:
        key_usage = extensions.get_extension_for_class(x509.KeyUsage).value
    except x509.ExtensionNotFound:
        return is_ca
    return is_ca and key_usage.key_cert_sign


def _build_san_extension(
    common_name: str,
    san_dns_names: Sequence[str],
    san_ip_addresses: Sequence[str],
) -> x509.SubjectAlternativeName:
    # A string is also a sequence of strings, and would become one name per character.
    if isinstance(san_dns_names, str) or isinstance(san_ip_addresses, str):
        raise InvalidCryptoParameterError(
            message="SAN names and addresses must be given as a sequence of strings.",
        )
    names: list[x509.GeneralName] = []
    for dns_name in san_dns_names:
        if not dns_name:
            raise InvalidCryptoParameterError(
                message="SAN DNS name cannot be empty.",
            )
        names.append(_build_dns_name(dns_name=dns_name))
    for ip_str in san_ip_addresses:
        try:
            names.append(x509.IPAddress(ipaddress.ip_address(ip_str)))
        except ValueError:
            raise InvalidCryptoParameterError(
                message=f"Invalid SAN IP address: '{ip_str}'.",
            ) from None
    # Modern TLS stacks ignore CN unless a SAN entry is present; fall back to CN when
    # no explicit SANs are supplied.
    if not names:
        try:
            names.append(x509.IPAddress(ipaddress.ip_address(common_name)))
        except ValueError:
            names.append(_build_dns_name(dns_name=common_name))
    return x509.SubjectAlternativeName(names)


@dataclass(frozen=True)
class KeyPair:
    """Asymmetric key pair holding private and public key bytes.

    The private key bytes are redacted from `repr()` output.

    Attributes:
        private_key: Raw (X25519/Ed25519) or PKCS#8 PEM (RSA) private key bytes.
        public_key: Raw (X25519/Ed25519) or SubjectPublicKeyInfo PEM (RSA) public key
            bytes.
    """

    private_key: bytes
    public_key: bytes

    def __repr__(self) -> str:
        return (
            f"KeyPair(private_key=<redacted {len(self.private_key)} bytes>, "
            f"public_key=<{len(self.public_key)} bytes>)"
        )


@dataclass(frozen=True)
class TlsCertificateBundle:
    """PEM-encoded X.509 certificate and matching private key.

    The private key bytes are redacted from `repr()` output.

    Attributes:
        certificate_pem: PEM-encoded X.509 certificate bytes.
        private_key_pem: Unencrypted PKCS#8 PEM-encoded private key bytes.
    """

    certificate_pem: bytes
    private_key_pem: bytes

    def __repr__(self) -> str:
        return (
            f"TlsCertificateBundle(certificate_pem=<{len(self.certificate_pem)} bytes>, "
            f"private_key_pem=<redacted {len(self.private_key_pem)} bytes>)"
        )


def random_bytes(length: int) -> bytes:
    """Generates `length` cryptographically secure random bytes.

    Args:
        length: Number of bytes to generate (`>= 0`).

    Returns:
        Random byte string of length `length`.

    Raises:
        InvalidCryptoParameterError: If `length` is negative or not an integer.
    """
    if isinstance(length, bool) or not isinstance(length, int) or length < 0:
        raise InvalidCryptoParameterError(
            message="'length' must be a non-negative integer.",
        )
    return os.urandom(length)


def generate_symmetric_key(length: int = 32) -> bytes:
    """Generates a cryptographically secure random symmetric key.

    Args:
        length: Key size in bytes (must be positive, defaults to 32 for 256-bit keys).

    Returns:
        Random key bytes of length `length`.

    Raises:
        InvalidCryptoParameterError: If `length` is not a positive integer.
    """
    _validate_positive_int(value=length, parameter_name="length")
    return os.urandom(length)


def constant_time_compare(left: bytes, right: bytes) -> bool:
    """Compares two byte strings in constant time."""
    _validate_bytes(value=left, parameter_name="left")
    _validate_bytes(value=right, parameter_name="right")
    return hmac.compare_digest(left, right)


def hash_bytes(
    data: bytes,
    algorithm: HashAlgorithm = HashAlgorithm.SHA256,
) -> bytes:
    """Computes a cryptographic digest of `data`.

    Args:
        data: Input bytes to hash.
        algorithm: Hash algorithm to use.

    Returns:
        Raw digest bytes.

    Raises:
        InvalidCryptoParameterError: If `data` is not bytes or `algorithm` is unsupported.
    """
    _validate_bytes(value=data, parameter_name="data")
    return _hashlib_constructor(algorithm=algorithm)(data).digest()


def hmac_digest(
    key: bytes,
    data: bytes,
    algorithm: HashAlgorithm = HashAlgorithm.SHA256,
) -> bytes:
    """Computes an HMAC digest over `data` using `key`.

    Args:
        key: Secret HMAC key bytes.
        data: Input bytes to authenticate.
        algorithm: Underlying hash algorithm.

    Returns:
        Raw MAC bytes.

    Raises:
        InvalidCryptoParameterError: If inputs are invalid or `algorithm` is unsupported.
    """
    _validate_bytes(value=key, parameter_name="key")
    _validate_bytes(value=data, parameter_name="data")
    if not key:
        raise InvalidCryptoParameterError(message="HMAC key cannot be empty.")
    return hmac.new(key, data, _hashlib_constructor(algorithm=algorithm)).digest()


def verify_hmac(
    key: bytes,
    data: bytes,
    expected_mac: bytes,
    algorithm: HashAlgorithm = HashAlgorithm.SHA256,
) -> bool:
    """Verifies an HMAC digest in constant time.

    Args:
        key: Secret HMAC key bytes.
        data: Authenticated input bytes.
        expected_mac: MAC bytes to verify against.
        algorithm: Underlying hash algorithm.

    Returns:
        `True` if the MAC matches, `False` otherwise.

    Raises:
        InvalidCryptoParameterError: If inputs are invalid or `algorithm` is unsupported.
    """
    _validate_bytes(value=expected_mac, parameter_name="expected_mac")
    computed = hmac_digest(key=key, data=data, algorithm=algorithm)
    return hmac.compare_digest(computed, expected_mac)


def derive_key_hkdf(
    input_key_material: bytes,
    length: int = 32,
    salt: bytes | None = None,
    info: bytes = b"",
    algorithm: HashAlgorithm = HashAlgorithm.SHA256,
) -> bytes:
    """Derives a fixed-length key using HKDF.

    Args:
        input_key_material: Non-empty input secret bytes.
        length: Desired derived key length in bytes.
        salt: Optional salt bytes (`None` uses an all-zero salt per RFC 5869).
        info: Optional context and application-specific info bytes.
        algorithm: Underlying hash algorithm.

    Returns:
        Derived key bytes of length `length`.

    Raises:
        InvalidCryptoParameterError: If parameters are invalid or `length` exceeds the
            HKDF maximum for the chosen hash algorithm.
    """
    _validate_bytes(value=input_key_material, parameter_name="input_key_material")
    if not input_key_material:
        raise InvalidCryptoParameterError(
            message="'input_key_material' cannot be empty.",
        )
    _validate_positive_int(value=length, parameter_name="length")
    if salt is not None:
        _validate_bytes(value=salt, parameter_name="salt")
    _validate_bytes(value=info, parameter_name="info")
    hash_alg = _cryptography_hash_algorithm(algorithm=algorithm)
    try:
        hkdf = HKDF(
            algorithm=hash_alg,
            length=length,
            salt=salt,
            info=info if info else None,
        )
        return hkdf.derive(input_key_material)
    except ValueError as exc:
        raise InvalidCryptoParameterError(message=str(exc)) from None


def generate_x25519_keypair() -> KeyPair:
    """Generates an X25519 key-exchange pair with raw 32-byte keys."""
    private_obj = x25519.X25519PrivateKey.generate()
    private_raw = private_obj.private_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PrivateFormat.Raw,
        encryption_algorithm=serialization.NoEncryption(),
    )
    public_raw = private_obj.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    return KeyPair(private_key=private_raw, public_key=public_raw)


def x25519_exchange(private_key: bytes, peer_public_key: bytes) -> bytes:
    """Performs an X25519 Diffie-Hellman exchange and returns the 32-byte shared secret.

    Args:
        private_key: Local 32-byte raw X25519 private key.
        peer_public_key: Peer's 32-byte raw X25519 public key.

    Returns:
        32-byte raw shared secret. Pass this through a KDF (or use
        `x25519_derive_key`) before using it as a symmetric cipher key.

    Raises:
        InvalidCryptoParameterError: If either key is invalid or produces a low-order
            all-zero shared secret.
    """
    _validate_bytes(value=private_key, parameter_name="private_key")
    _validate_bytes(value=peer_public_key, parameter_name="peer_public_key")
    try:
        priv = x25519.X25519PrivateKey.from_private_bytes(private_key)
        pub = x25519.X25519PublicKey.from_public_bytes(peer_public_key)
        return priv.exchange(pub)
    except ValueError as exc:
        raise InvalidCryptoParameterError(
            message=f"X25519 key exchange failed: {exc}",
        ) from None


def x25519_derive_key(
    private_key: bytes,
    peer_public_key: bytes,
    length: int = 32,
    salt: bytes | None = None,
    info: bytes = b"",
) -> bytes:
    """Performs an X25519 exchange and derives a symmetric key via HKDF-SHA256.

    Args:
        private_key: Local 32-byte raw X25519 private key.
        peer_public_key: Peer's 32-byte raw X25519 public key.
        length: Desired derived key length in bytes.
        salt: Optional HKDF salt bytes.
        info: Optional HKDF context info bytes.

    Returns:
        Derived key bytes of length `length`.

    Raises:
        InvalidCryptoParameterError: If keys or HKDF parameters are invalid.
    """
    shared_secret = x25519_exchange(
        private_key=private_key,
        peer_public_key=peer_public_key,
    )
    return derive_key_hkdf(
        input_key_material=shared_secret,
        length=length,
        salt=salt,
        info=info,
        algorithm=HashAlgorithm.SHA256,
    )


def generate_ed25519_keypair() -> KeyPair:
    """Generates an Ed25519 signing key pair with raw 32-byte keys."""
    private_obj = ed25519.Ed25519PrivateKey.generate()
    private_raw = private_obj.private_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PrivateFormat.Raw,
        encryption_algorithm=serialization.NoEncryption(),
    )
    public_raw = private_obj.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    return KeyPair(private_key=private_raw, public_key=public_raw)


def ed25519_sign(private_key: bytes, data: bytes) -> bytes:
    """Signs `data` with a raw 32-byte Ed25519 private key.

    Args:
        private_key: 32-byte raw Ed25519 private key.
        data: Message bytes to sign.

    Returns:
        64-byte Ed25519 signature.

    Raises:
        InvalidCryptoParameterError: If `private_key` or `data` is invalid.
    """
    _validate_bytes(value=private_key, parameter_name="private_key")
    _validate_bytes(value=data, parameter_name="data")
    try:
        priv = ed25519.Ed25519PrivateKey.from_private_bytes(private_key)
    except ValueError as exc:
        raise InvalidCryptoParameterError(
            message=f"Invalid Ed25519 private key: {exc}",
        ) from None
    return priv.sign(data)


def ed25519_verify(public_key: bytes, data: bytes, signature: bytes) -> None:
    """Verifies an Ed25519 signature over `data`.

    Args:
        public_key: 32-byte raw Ed25519 public key.
        data: Signed message bytes.
        signature: 64-byte Ed25519 signature.

    Raises:
        InvalidCryptoParameterError: If `public_key`, `data`, or `signature` has an
            invalid type or `public_key` is malformed.
        SignatureVerificationError: If the signature does not match.
    """
    _validate_bytes(value=public_key, parameter_name="public_key")
    _validate_bytes(value=data, parameter_name="data")
    _validate_bytes(value=signature, parameter_name="signature")
    try:
        pub = ed25519.Ed25519PublicKey.from_public_bytes(public_key)
    except ValueError as exc:
        raise InvalidCryptoParameterError(
            message=f"Invalid Ed25519 public key: {exc}",
        ) from None
    try:
        pub.verify(signature, data)
    except InvalidSignature:
        raise SignatureVerificationError() from None


def generate_rsa_keypair(key_size: int = 2048) -> KeyPair:
    """Generates an RSA key pair encoded as PKCS#8 and SubjectPublicKeyInfo PEM bytes.

    Args:
        key_size: Modulus size in bits (at least 2048).

    Returns:
        `KeyPair` containing PEM-encoded private and public keys.

    Raises:
        InvalidCryptoParameterError: If `key_size` is smaller than 2048.
    """
    _validate_positive_int(value=key_size, parameter_name="key_size")
    if key_size < 2048:
        raise InvalidCryptoParameterError(
            message="RSA key size must be at least 2048 bits.",
        )
    private_obj = rsa.generate_private_key(public_exponent=65537, key_size=key_size)
    private_pem = private_obj.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    public_pem = private_obj.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    return KeyPair(private_key=private_pem, public_key=public_pem)


def rsa_oaep_encrypt(public_key_pem: bytes, plaintext: bytes) -> bytes:
    """Encrypts `plaintext` with RSA-OAEP (MGF1-SHA256, SHA-256).

    Args:
        public_key_pem: PEM-encoded RSA public key.
        plaintext: Plaintext bytes (must fit within the RSA-OAEP size limit for the key).

    Returns:
        Encrypted ciphertext bytes.

    Raises:
        InvalidCryptoParameterError: If the key is invalid or `plaintext` is too large.
    """
    _validate_bytes(value=public_key_pem, parameter_name="public_key_pem")
    _validate_bytes(value=plaintext, parameter_name="plaintext")
    try:
        pub = serialization.load_pem_public_key(public_key_pem)
    except ValueError as exc:
        raise InvalidCryptoParameterError(
            message=f"Invalid PEM public key: {exc}",
        ) from None
    if not isinstance(pub, rsa.RSAPublicKey):
        raise InvalidCryptoParameterError(
            message="Expected an RSA public key.",
        )
    try:
        return pub.encrypt(
            plaintext,
            padding.OAEP(
                mgf=padding.MGF1(algorithm=hashes.SHA256()),
                algorithm=hashes.SHA256(),
                label=None,
            ),
        )
    except ValueError as exc:
        raise InvalidCryptoParameterError(
            message=f"RSA-OAEP encryption failed: {exc}",
        ) from None


def rsa_oaep_decrypt(private_key_pem: bytes, ciphertext: bytes) -> bytes:
    """Decrypts RSA-OAEP (MGF1-SHA256, SHA-256) ciphertext.

    Args:
        private_key_pem: Unencrypted PEM-encoded RSA private key.
        ciphertext: Ciphertext bytes produced by `rsa_oaep_encrypt()`.

    Returns:
        Decrypted plaintext bytes.

    Raises:
        InvalidCryptoParameterError: If `private_key_pem` is not a valid RSA private key.
        DecryptionError: If decryption fails.
    """
    _validate_bytes(value=private_key_pem, parameter_name="private_key_pem")
    _validate_bytes(value=ciphertext, parameter_name="ciphertext")
    try:
        priv = serialization.load_pem_private_key(private_key_pem, password=None)
    except (ValueError, TypeError) as exc:
        raise InvalidCryptoParameterError(
            message=f"Invalid PEM private key: {exc}",
        ) from None
    if not isinstance(priv, rsa.RSAPrivateKey):
        raise InvalidCryptoParameterError(
            message="Expected an RSA private key.",
        )
    try:
        return priv.decrypt(
            ciphertext,
            padding.OAEP(
                mgf=padding.MGF1(algorithm=hashes.SHA256()),
                algorithm=hashes.SHA256(),
                label=None,
            ),
        )
    except ValueError:
        raise DecryptionError() from None


def generate_self_signed_tls_certificate(
    common_name: str,
    san_dns_names: Sequence[str] = (),
    san_ip_addresses: Sequence[str] = (),
    validity_days: int = 365,
    key_type: Literal["ecdsa", "rsa"] = "ecdsa",
    rsa_key_size: int = 2048,
    is_ca: bool = False,
) -> TlsCertificateBundle:
    """Generates a self-signed X.509 certificate and private key in PEM format.

    When neither `san_dns_names` nor `san_ip_addresses` is provided, `common_name` is
    added as a Subject Alternative Name (IP address if valid, otherwise DNS name),
    unless the certificate is a Certificate Authority.

    Args:
        common_name: Non-empty certificate Common Name (CN) of at most 64 characters.
        san_dns_names: Optional DNS Subject Alternative Names.
        san_ip_addresses: Optional IPv4/IPv6 Subject Alternative Names.
        validity_days: Certificate lifetime in days (positive integer).
        key_type: `"ecdsa"` (P-256) or `"rsa"`.
        rsa_key_size: RSA modulus size in bits when `key_type == "rsa"`.
        is_ca: Whether to mark the certificate as a Certificate Authority.

    Returns:
        `TlsCertificateBundle` with PEM-encoded certificate and private key.

    Raises:
        InvalidCryptoParameterError: If any parameter is invalid.
    """
    subject = _build_subject(common_name=common_name)
    _validate_positive_int(value=validity_days, parameter_name="validity_days")
    private_key = _generate_tls_private_key(
        key_type=key_type,
        rsa_key_size=rsa_key_size,
    )
    now = datetime.datetime.now(datetime.UTC)
    builder = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(private_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now)
        .not_valid_after(_get_validity_end(start=now, validity_days=validity_days))
        .add_extension(
            x509.BasicConstraints(ca=is_ca, path_length=None),
            critical=True,
        )
    )
    # The name of a CA is not a host name, so it is not used as a SAN.
    if not is_ca or san_dns_names or san_ip_addresses:
        builder = builder.add_extension(
            _build_san_extension(
                common_name=common_name,
                san_dns_names=san_dns_names,
                san_ip_addresses=san_ip_addresses,
            ),
            critical=False,
        )
    if is_ca:
        builder = builder.add_extension(
            x509.SubjectKeyIdentifier.from_public_key(private_key.public_key()),
            critical=False,
        ).add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=True,
                crl_sign=True,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
    else:
        builder = builder.add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=(key_type == "rsa"),
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=False,
                crl_sign=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        ).add_extension(
            x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]),
            critical=False,
        )
    certificate = builder.sign(private_key=private_key, algorithm=hashes.SHA256())
    return TlsCertificateBundle(
        certificate_pem=certificate.public_bytes(serialization.Encoding.PEM),
        private_key_pem=private_key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        ),
    )


def generate_signed_tls_certificate(
    common_name: str,
    ca_certificate_pem: bytes,
    ca_private_key_pem: bytes,
    san_dns_names: Sequence[str] = (),
    san_ip_addresses: Sequence[str] = (),
    validity_days: int = 365,
    key_type: Literal["ecdsa", "rsa"] = "ecdsa",
    rsa_key_size: int = 2048,
) -> TlsCertificateBundle:
    """Generates a leaf TLS certificate signed by the given CA certificate and key.

    When neither `san_dns_names` nor `san_ip_addresses` is provided, `common_name` is
    added as a Subject Alternative Name (IP address if valid, otherwise DNS name).

    Args:
        common_name: Non-empty certificate Common Name (CN) of at most 64 characters.
        ca_certificate_pem: PEM-encoded certificate marked as a CA.
        ca_private_key_pem: Unencrypted PEM-encoded CA private key.
        san_dns_names: Optional DNS Subject Alternative Names.
        san_ip_addresses: Optional IPv4/IPv6 Subject Alternative Names.
        validity_days: Certificate lifetime in days (positive integer).
        key_type: `"ecdsa"` (P-256) or `"rsa"`.
        rsa_key_size: RSA modulus size in bits when `key_type == "rsa"`.

    Returns:
        `TlsCertificateBundle` with PEM-encoded leaf certificate and private key.

    Raises:
        InvalidCryptoParameterError: If the CA materials or certificate parameters are
            invalid.
    """
    subject = _build_subject(common_name=common_name)
    _validate_bytes(value=ca_certificate_pem, parameter_name="ca_certificate_pem")
    _validate_bytes(value=ca_private_key_pem, parameter_name="ca_private_key_pem")
    _validate_positive_int(value=validity_days, parameter_name="validity_days")

    try:
        ca_cert = x509.load_pem_x509_certificate(ca_certificate_pem)
    except ValueError as exc:
        raise InvalidCryptoParameterError(
            message=f"Invalid CA certificate PEM: {exc}",
        ) from None
    if not _can_sign_certificates(certificate=ca_cert):
        raise InvalidCryptoParameterError(
            message=(
                "The CA certificate is not marked as a Certificate Authority that may "
                "sign certificates."
            ),
        )
    now = datetime.datetime.now(datetime.UTC)
    if not ca_cert.not_valid_before_utc <= now <= ca_cert.not_valid_after_utc:
        raise InvalidCryptoParameterError(
            message="The CA certificate has expired or is not valid yet.",
        )
    try:
        ca_private_key = serialization.load_pem_private_key(
            ca_private_key_pem,
            password=None,
        )
    except (ValueError, TypeError) as exc:
        raise InvalidCryptoParameterError(
            message=f"Invalid CA private key PEM: {exc}",
        ) from None
    if not isinstance(
        ca_private_key,
        (ec.EllipticCurvePrivateKey, rsa.RSAPrivateKey),
    ):
        raise InvalidCryptoParameterError(
            message="CA private key must be an ECDSA or RSA key.",
        )
    if ca_cert.public_key().public_bytes(
        encoding=serialization.Encoding.DER,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    ) != ca_private_key.public_key().public_bytes(
        encoding=serialization.Encoding.DER,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    ):
        raise InvalidCryptoParameterError(
            message="CA private key does not match the CA certificate's public key.",
        )

    private_key = _generate_tls_private_key(
        key_type=key_type,
        rsa_key_size=rsa_key_size,
    )
    now = datetime.datetime.now(datetime.UTC)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(ca_cert.subject)
        .public_key(private_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now)
        .not_valid_after(_get_validity_end(start=now, validity_days=validity_days))
        .add_extension(
            x509.BasicConstraints(ca=False, path_length=None),
            critical=True,
        )
        .add_extension(
            _build_authority_key_identifier(
                ca_certificate=ca_cert, ca_public_key=ca_private_key.public_key()
            ),
            critical=False,
        )
        .add_extension(
            _build_san_extension(
                common_name=common_name,
                san_dns_names=san_dns_names,
                san_ip_addresses=san_ip_addresses,
            ),
            critical=False,
        )
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=(key_type == "rsa"),
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=False,
                crl_sign=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(
            x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]),
            critical=False,
        )
        .sign(private_key=ca_private_key, algorithm=hashes.SHA256())
    )
    return TlsCertificateBundle(
        certificate_pem=certificate.public_bytes(serialization.Encoding.PEM),
        private_key_pem=private_key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        ),
    )
