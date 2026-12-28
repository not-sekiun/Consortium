import abc
import base64
import binascii
import gzip
import hashlib
import hmac
import io
import os
import struct
import zlib
from typing import Literal, Protocol, Self

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes, padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM, ChaCha20Poly1305
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from consortium.framework.framework_exceptions.crypto_framework_exceptions import (
    CompressionError,
    DecompressionLimitExceededError,
    DecryptionError,
    EncodingError,
    FramingError,
    InvalidCryptoParameterError,
)

_AES_KEY_SIZES = (16, 24, 32)
_AEAD_NONCE_SIZE = 12
_AEAD_TAG_SIZE = 16
_AES_CBC_IV_SIZE = 16
_AES_CBC_BLOCK_SIZE = 16
_HMAC_SHA256_SIZE = 32
_XOR_CHUNK_SIZE = 65536
_GZIP_READ_CHUNK_SIZE = 65536
_HEX_BYTES = frozenset(b"0123456789abcdefABCDEF")
_URLSAFE_TO_STANDARD_B64 = bytes.maketrans(b"-_", b"+/")
_LENGTH_PREFIX_FORMATS: dict[tuple[int, str], str] = {
    (2, "big"): ">H",
    (2, "little"): "<H",
    (4, "big"): ">I",
    (4, "little"): "<I",
    (8, "big"): ">Q",
    (8, "little"): "<Q",
}


def _validate_non_bool_int(value: int, parameter_name: str) -> None:
    if isinstance(value, bool) or not isinstance(value, int):
        raise InvalidCryptoParameterError(
            message=f"'{parameter_name}' must be an integer.",
        )


def _validate_optional_max_size(
    max_decompressed_size: int | None,
) -> None:
    if max_decompressed_size is None:
        return
    _validate_non_bool_int(
        value=max_decompressed_size,
        parameter_name="max_decompressed_size",
    )
    if max_decompressed_size < 0:
        raise InvalidCryptoParameterError(
            message="'max_decompressed_size' must be non-negative or None.",
        )


def _validate_bytes_input(data: bytes, parameter_name: str) -> None:
    if not isinstance(data, bytes):
        raise InvalidCryptoParameterError(
            message=f"'{parameter_name}' must be bytes.",
        )


class Transform(Protocol):
    """Protocol for reversible byte-to-byte transforms usable in a `TransformPipeline`."""

    def forward(self, data: bytes) -> bytes:
        """Applies the forward transform (encrypt, encode, compress, or frame)."""
        ...

    def reverse(self, data: bytes) -> bytes:
        """Applies the inverse transform (decrypt, decode, decompress, or unframe)."""
        ...


class BaseAeadTransform(abc.ABC):
    """Base class for authenticated encryption transforms that accept associated data."""

    @abc.abstractmethod
    def forward(self, data: bytes, aad: bytes = b"") -> bytes:
        """Encrypts and authenticates `data` with optional associated data `aad`."""

    @abc.abstractmethod
    def reverse(self, data: bytes, aad: bytes = b"") -> bytes:
        """Authenticates and decrypts `data` with optional associated data `aad`."""


class AesGcmTransform(BaseAeadTransform):
    """AES-GCM authenticated encryption transform.

    Wire format: `nonce (12 bytes) || ciphertext || tag (16 bytes)`.
    A fresh random 12-byte nonce is generated for every `forward()` call.

    Args:
        key: Symmetric AES key of length 16, 24, or 32 bytes.

    Raises:
        InvalidCryptoParameterError: If `key` is not `bytes` of length 16, 24, or 32.
    """

    def __init__(self, key: bytes):
        _validate_bytes_input(data=key, parameter_name="key")
        if len(key) not in _AES_KEY_SIZES:
            raise InvalidCryptoParameterError(
                message="AES-GCM key must be 16, 24, or 32 bytes long.",
            )
        self._key_length = len(key)
        self._cipher = AESGCM(key)

    def __repr__(self) -> str:
        return f"AesGcmTransform(key_bits={self._key_length * 8})"

    def forward(self, data: bytes, aad: bytes = b"") -> bytes:
        """Encrypts `data` with AES-GCM and prepends a random 12-byte nonce.

        Args:
            data: Plaintext bytes to encrypt.
            aad: Optional associated authenticated data.

        Returns:
            `nonce || ciphertext || tag`.
        """
        nonce = os.urandom(_AEAD_NONCE_SIZE)
        ciphertext = self._cipher.encrypt(nonce, data, aad if aad else None)
        return nonce + ciphertext

    def reverse(self, data: bytes, aad: bytes = b"") -> bytes:
        """Verifies and decrypts an AES-GCM payload produced by `forward()`.

        Args:
            data: `nonce (12B) || ciphertext || tag (16B)`.
            aad: Associated authenticated data matching the encryption call.

        Returns:
            Decrypted plaintext bytes.

        Raises:
            DecryptionError: If the input is truncated, corrupted, or fails
                authentication.
        """
        if len(data) < _AEAD_NONCE_SIZE + _AEAD_TAG_SIZE:
            raise DecryptionError()
        nonce = data[:_AEAD_NONCE_SIZE]
        ciphertext = data[_AEAD_NONCE_SIZE:]
        try:
            return self._cipher.decrypt(nonce, ciphertext, aad if aad else None)
        except InvalidTag:
            raise DecryptionError() from None


class ChaCha20Poly1305Transform(BaseAeadTransform):
    """ChaCha20-Poly1305 authenticated encryption transform.

    Wire format: `nonce (12 bytes) || ciphertext || tag (16 bytes)`.
    A fresh random 12-byte nonce is generated for every `forward()` call.

    Args:
        key: 32-byte symmetric key.

    Raises:
        InvalidCryptoParameterError: If `key` is not 32 bytes.
    """

    def __init__(self, key: bytes):
        _validate_bytes_input(data=key, parameter_name="key")
        if len(key) != 32:
            raise InvalidCryptoParameterError(
                message="ChaCha20-Poly1305 key must be 32 bytes long.",
            )
        self._cipher = ChaCha20Poly1305(key)

    def __repr__(self) -> str:
        return "ChaCha20Poly1305Transform(key_bits=256)"

    def forward(self, data: bytes, aad: bytes = b"") -> bytes:
        """Encrypts `data` with ChaCha20-Poly1305 and prepends a random 12-byte nonce.

        Args:
            data: Plaintext bytes to encrypt.
            aad: Optional associated authenticated data.

        Returns:
            `nonce || ciphertext || tag`.
        """
        nonce = os.urandom(_AEAD_NONCE_SIZE)
        ciphertext = self._cipher.encrypt(nonce, data, aad if aad else None)
        return nonce + ciphertext

    def reverse(self, data: bytes, aad: bytes = b"") -> bytes:
        """Verifies and decrypts a ChaCha20-Poly1305 payload produced by `forward()`.

        Args:
            data: `nonce (12B) || ciphertext || tag (16B)`.
            aad: Associated authenticated data matching the encryption call.

        Returns:
            Decrypted plaintext bytes.

        Raises:
            DecryptionError: If the input is truncated, corrupted, or fails
                authentication.
        """
        if len(data) < _AEAD_NONCE_SIZE + _AEAD_TAG_SIZE:
            raise DecryptionError()
        nonce = data[:_AEAD_NONCE_SIZE]
        ciphertext = data[_AEAD_NONCE_SIZE:]
        try:
            return self._cipher.decrypt(nonce, ciphertext, aad if aad else None)
        except InvalidTag:
            raise DecryptionError() from None


class AesCbcHmacTransform(BaseAeadTransform):
    """Encrypt-then-MAC transform using AES-CBC (PKCS#7) and HMAC-SHA256.

    Wire format: `iv (16 bytes) || ciphertext (16-byte blocks) || hmac_sha256 (32 bytes)`.
    The HMAC covers `iv || ciphertext || aad || uint64_be(len(aad))` and is verified
    before decryption.

    Args:
        encryption_key: AES key of length 16, 24, or 32 bytes.
        mac_key: HMAC-SHA256 key of at least 16 bytes, independent of `encryption_key`.

    Raises:
        InvalidCryptoParameterError: If key types or lengths are invalid.
    """

    def __init__(self, encryption_key: bytes, mac_key: bytes):
        _validate_bytes_input(data=encryption_key, parameter_name="encryption_key")
        _validate_bytes_input(data=mac_key, parameter_name="mac_key")
        if len(encryption_key) not in _AES_KEY_SIZES:
            raise InvalidCryptoParameterError(
                message="AES-CBC encryption key must be 16, 24, or 32 bytes long.",
            )
        if len(mac_key) < 16:
            raise InvalidCryptoParameterError(
                message="HMAC-SHA256 MAC key must be at least 16 bytes long.",
            )
        self._encryption_key = encryption_key
        self._mac_key = mac_key

    @classmethod
    def from_master_key(
        cls,
        master_key: bytes,
        key_size: int = 32,
        salt: bytes | None = None,
    ) -> Self:
        """Derives independent AES-CBC and HMAC-SHA256 keys from a master key via HKDF-SHA256.

        Args:
            master_key: Master key material of at least 16 bytes.
            key_size: AES encryption key length in bytes (16, 24, or 32).
            salt: Optional HKDF salt bytes.

        Returns:
            A configured `AesCbcHmacTransform`.

        Raises:
            InvalidCryptoParameterError: If `master_key` is shorter than 16 bytes or
                `key_size` is not 16, 24, or 32.
        """
        _validate_bytes_input(data=master_key, parameter_name="master_key")
        if len(master_key) < 16:
            raise InvalidCryptoParameterError(
                message="Master key must be at least 16 bytes long.",
            )
        _validate_non_bool_int(value=key_size, parameter_name="key_size")
        if key_size not in _AES_KEY_SIZES:
            raise InvalidCryptoParameterError(
                message="'key_size' must be 16, 24, or 32.",
            )
        if salt is not None:
            _validate_bytes_input(data=salt, parameter_name="salt")
        hkdf = HKDF(
            algorithm=hashes.SHA256(),
            length=key_size + _HMAC_SHA256_SIZE,
            salt=salt,
            info=b"consortium-aes-cbc-hmac-v1",
        )
        derived = hkdf.derive(master_key)
        return cls(
            encryption_key=derived[:key_size],
            mac_key=derived[key_size:],
        )

    def __repr__(self) -> str:
        return f"AesCbcHmacTransform(key_bits={len(self._encryption_key) * 8})"

    def _compute_tag(self, iv: bytes, ciphertext: bytes, aad: bytes) -> bytes:
        mac = hmac.new(self._mac_key, digestmod=hashlib.sha256)
        mac.update(iv)
        mac.update(ciphertext)
        mac.update(aad)
        mac.update(struct.pack(">Q", len(aad)))
        return mac.digest()

    def forward(self, data: bytes, aad: bytes = b"") -> bytes:
        """Pads, encrypts with AES-CBC, and appends an HMAC-SHA256 tag.

        Args:
            data: Plaintext bytes to encrypt.
            aad: Optional associated authenticated data.

        Returns:
            `iv || ciphertext || tag`.
        """
        iv = os.urandom(_AES_CBC_IV_SIZE)
        padder = padding.PKCS7(_AES_CBC_BLOCK_SIZE * 8).padder()
        padded = padder.update(data) + padder.finalize()
        encryptor = Cipher(
            algorithms.AES(self._encryption_key),
            modes.CBC(iv),
        ).encryptor()
        ciphertext = encryptor.update(padded) + encryptor.finalize()
        tag = self._compute_tag(iv=iv, ciphertext=ciphertext, aad=aad)
        return iv + ciphertext + tag

    def reverse(self, data: bytes, aad: bytes = b"") -> bytes:
        """Verifies the HMAC-SHA256 tag, decrypts AES-CBC, and removes PKCS#7 padding.

        Args:
            data: `iv (16B) || ciphertext || tag (32B)`.
            aad: Associated authenticated data matching the encryption call.

        Returns:
            Decrypted plaintext bytes.

        Raises:
            DecryptionError: If the input is truncated, corrupted, or fails
                authentication.
        """
        min_length = _AES_CBC_IV_SIZE + _AES_CBC_BLOCK_SIZE + _HMAC_SHA256_SIZE
        if len(data) < min_length:
            raise DecryptionError()
        iv = data[:_AES_CBC_IV_SIZE]
        ciphertext = data[_AES_CBC_IV_SIZE:-_HMAC_SHA256_SIZE]
        tag = data[-_HMAC_SHA256_SIZE:]
        if len(ciphertext) % _AES_CBC_BLOCK_SIZE != 0:
            raise DecryptionError()
        expected_tag = self._compute_tag(iv=iv, ciphertext=ciphertext, aad=aad)
        if not hmac.compare_digest(tag, expected_tag):
            raise DecryptionError()
        decryptor = Cipher(
            algorithms.AES(self._encryption_key),
            modes.CBC(iv),
        ).decryptor()
        padded = decryptor.update(ciphertext) + decryptor.finalize()
        unpadder = padding.PKCS7(_AES_CBC_BLOCK_SIZE * 8).unpadder()
        try:
            return unpadder.update(padded) + unpadder.finalize()
        except ValueError:
            raise DecryptionError() from None


class XorTransform:
    """Repeating-key XOR obfuscation transform.

    This transform provides lightweight obfuscation only and does not provide
    cryptographic confidentiality or integrity.

    Args:
        key: Non-empty byte sequence repeated across the input.

    Raises:
        InvalidCryptoParameterError: If `key` is not non-empty `bytes`.
    """

    def __init__(self, key: bytes):
        _validate_bytes_input(data=key, parameter_name="key")
        if not key:
            raise InvalidCryptoParameterError(
                message="XOR key cannot be empty.",
            )
        self._key = key

    def __repr__(self) -> str:
        return f"XorTransform(key_length={len(self._key)})"

    def _apply(self, data: bytes) -> bytes:
        if not data:
            return b""
        key = self._key
        key_len = len(key)
        # Process in bounded chunks to keep temporary allocations small on large inputs.
        out = bytearray()
        view = memoryview(data)
        offset = 0
        total = len(data)
        while offset < total:
            chunk = view[offset : offset + _XOR_CHUNK_SIZE]
            chunk_len = len(chunk)
            key_offset = offset % key_len
            rotated_key = key[key_offset:] + key[:key_offset]
            repeated = (rotated_key * (chunk_len // key_len + 1))[:chunk_len]
            xored = (
                int.from_bytes(chunk, "big") ^ int.from_bytes(repeated, "big")
            ).to_bytes(chunk_len, "big")
            out.extend(xored)
            offset += chunk_len
        return bytes(out)

    def forward(self, data: bytes) -> bytes:
        """XORs `data` with the repeating key."""
        return self._apply(data=data)

    def reverse(self, data: bytes) -> bytes:
        """XORs `data` with the repeating key (inverse of `forward()`)."""
        return self._apply(data=data)


class Base64Transform:
    """Strict Base64 encoding and decoding transform.

    Args:
        url_safe: Use the URL- and filename-safe alphabet (`-` and `_`) instead of
            `+` and `/`.
        strip_padding: Omit trailing `=` padding characters on `forward()` and restore
            missing padding on `reverse()`.
    """

    def __init__(self, url_safe: bool = False, strip_padding: bool = False):
        self.url_safe = url_safe
        self.strip_padding = strip_padding

    def forward(self, data: bytes) -> bytes:
        """Encodes `data` into Base64 ASCII bytes."""
        encoded = (
            base64.urlsafe_b64encode(data) if self.url_safe else base64.b64encode(data)
        )
        if self.strip_padding:
            return encoded.rstrip(b"=")
        return encoded

    def reverse(self, data: bytes) -> bytes:
        """Decodes Base64 ASCII bytes back to raw bytes.

        Raises:
            EncodingError: If `data` contains invalid characters or invalid padding.
        """
        padded = data
        if self.strip_padding and b"=" not in padded:
            remainder = len(padded) % 4
            if remainder == 1:
                raise EncodingError(message="Invalid Base64 input length.")
            if remainder:
                padded = padded + (b"=" * (4 - remainder))
        if self.url_safe:
            # stdlib urlsafe_b64decode does not expose validate=True; enforce the
            # URL-safe alphabet explicitly before delegating to strict b64decode.
            if b"+" in padded or b"/" in padded:
                raise EncodingError(
                    message="Input contains non-URL-safe Base64 characters.",
                )
            padded = padded.translate(_URLSAFE_TO_STANDARD_B64)
        try:
            return base64.b64decode(padded, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise EncodingError(message=f"Invalid Base64 data: {exc}") from None


class Base32Transform:
    """Base32 encoding and decoding transform.

    Args:
        strip_padding: Omit trailing `=` padding characters on `forward()` and restore
            missing padding on `reverse()`.
        lowercase: Emit lowercase Base32 on `forward()` and accept case-insensitive
            input on `reverse()`.
    """

    def __init__(self, strip_padding: bool = False, lowercase: bool = False):
        self.strip_padding = strip_padding
        self.lowercase = lowercase

    def forward(self, data: bytes) -> bytes:
        """Encodes `data` into Base32 ASCII bytes."""
        encoded = base64.b32encode(data)
        if self.strip_padding:
            encoded = encoded.rstrip(b"=")
        if self.lowercase:
            encoded = encoded.lower()
        return encoded

    def reverse(self, data: bytes) -> bytes:
        """Decodes Base32 ASCII bytes back to raw bytes.

        Raises:
            EncodingError: If `data` contains invalid characters or invalid padding.
        """
        normalized = data.upper() if self.lowercase else data
        if self.strip_padding and b"=" not in normalized:
            remainder = len(normalized) % 8
            if remainder in (1, 3, 6):
                raise EncodingError(message="Invalid Base32 input length.")
            if remainder:
                normalized = normalized + (b"=" * (8 - remainder))
        try:
            return base64.b32decode(normalized, casefold=False)
        except (binascii.Error, ValueError) as exc:
            raise EncodingError(message=f"Invalid Base32 data: {exc}") from None


class HexTransform:
    """Strict hexadecimal encoding and decoding transform.

    Args:
        uppercase: Emit uppercase hex digits (`0-9A-F`) on `forward()`.
    """

    def __init__(self, uppercase: bool = False):
        self.uppercase = uppercase

    def forward(self, data: bytes) -> bytes:
        """Encodes `data` into hexadecimal ASCII bytes."""
        encoded = data.hex()
        if self.uppercase:
            encoded = encoded.upper()
        return encoded.encode("ascii")

    def reverse(self, data: bytes) -> bytes:
        """Decodes hexadecimal ASCII bytes back to raw bytes.

        Rejects whitespace and non-hex characters strictly.

        Raises:
            EncodingError: If `data` has odd length or contains non-hexadecimal bytes.
        """
        if len(data) % 2 != 0:
            raise EncodingError(message="Hexadecimal input must have an even length.")
        if any(byte not in _HEX_BYTES for byte in data):
            raise EncodingError(
                message="Input contains non-hexadecimal characters.",
            )
        return bytes.fromhex(data.decode("ascii"))


class ZlibTransform:
    """zlib compression and decompression transform.

    Args:
        level: Compression level from `-1` (zlib default) to `9` (maximum).
        max_decompressed_size: Optional upper bound in bytes on decompressed output.
            Defaults to `None` (unbounded). Set an explicit cap when unpacking
            untrusted input to defend against decompression bombs.

    Raises:
        InvalidCryptoParameterError: If `level` is outside `[-1, 9]` or
            `max_decompressed_size` is negative.
    """

    def __init__(self, level: int = 6, max_decompressed_size: int | None = None):
        _validate_non_bool_int(value=level, parameter_name="level")
        if level < -1 or level > 9:
            raise InvalidCryptoParameterError(
                message="zlib compression 'level' must be between -1 and 9.",
            )
        _validate_optional_max_size(max_decompressed_size=max_decompressed_size)
        self.level = level
        self.max_decompressed_size = max_decompressed_size

    def forward(self, data: bytes) -> bytes:
        """Compresses `data` with zlib."""
        return zlib.compress(data, level=self.level)

    def reverse(self, data: bytes) -> bytes:
        """Decompresses a zlib stream, enforcing `max_decompressed_size` if configured.

        Raises:
            DecompressionLimitExceededError: If decompressed output exceeds
                `max_decompressed_size`.
            CompressionError: If `data` is corrupt, truncated, or has trailing bytes.
        """
        decompressor = zlib.decompressobj()
        try:
            if self.max_decompressed_size is None:
                output = decompressor.decompress(data) + decompressor.flush()
            else:
                output = decompressor.decompress(data, self.max_decompressed_size + 1)
                if (
                    len(output) > self.max_decompressed_size
                    or decompressor.unconsumed_tail
                ):
                    raise DecompressionLimitExceededError(
                        max_decompressed_size=self.max_decompressed_size,
                    )
                flushed = decompressor.flush()
                if len(output) + len(flushed) > self.max_decompressed_size:
                    raise DecompressionLimitExceededError(
                        max_decompressed_size=self.max_decompressed_size,
                    )
                output = output + flushed
        except zlib.error as exc:
            raise CompressionError(
                message=f"Failed to decompress zlib data: {exc}",
            ) from None

        if not decompressor.eof:
            raise CompressionError(message="Truncated zlib stream.")
        if decompressor.unused_data:
            raise CompressionError(
                message="Unexpected trailing bytes after zlib stream.",
            )
        return output


class GzipTransform:
    """gzip compression and decompression transform.

    Uses a deterministic header timestamp (`mtime=0`) on `forward()` so compressed
    frames do not leak host clock time.

    Args:
        level: Compression level from `0` (no compression) to `9` (maximum).
        max_decompressed_size: Optional upper bound in bytes on decompressed output.
            Defaults to `None` (unbounded). Set an explicit cap when unpacking
            untrusted input to defend against decompression bombs.

    Raises:
        InvalidCryptoParameterError: If `level` is outside `[0, 9]` or
            `max_decompressed_size` is negative.
    """

    def __init__(self, level: int = 6, max_decompressed_size: int | None = None):
        _validate_non_bool_int(value=level, parameter_name="level")
        if level < 0 or level > 9:
            raise InvalidCryptoParameterError(
                message="gzip compression 'level' must be between 0 and 9.",
            )
        _validate_optional_max_size(max_decompressed_size=max_decompressed_size)
        self.level = level
        self.max_decompressed_size = max_decompressed_size

    def forward(self, data: bytes) -> bytes:
        """Compresses `data` with gzip."""
        return gzip.compress(data, compresslevel=self.level, mtime=0)

    def reverse(self, data: bytes) -> bytes:
        """Decompresses a gzip stream, enforcing `max_decompressed_size` if configured.

        Raises:
            DecompressionLimitExceededError: If decompressed output exceeds
                `max_decompressed_size`.
            CompressionError: If `data` is corrupt or truncated.
        """
        if not data:
            raise CompressionError(message="Empty gzip stream.")
        output = bytearray()
        try:
            with gzip.GzipFile(fileobj=io.BytesIO(data), mode="rb") as reader:
                while True:
                    if self.max_decompressed_size is None:
                        read_size = _GZIP_READ_CHUNK_SIZE
                    else:
                        remaining = self.max_decompressed_size - len(output)
                        read_size = min(_GZIP_READ_CHUNK_SIZE, remaining + 1)
                    chunk = reader.read(read_size)
                    if not chunk:
                        break
                    output.extend(chunk)
                    if (
                        self.max_decompressed_size is not None
                        and len(output) > self.max_decompressed_size
                    ):
                        raise DecompressionLimitExceededError(
                            max_decompressed_size=self.max_decompressed_size,
                        )
        except DecompressionLimitExceededError:
            raise
        except (gzip.BadGzipFile, zlib.error, EOFError, OSError) as exc:
            raise CompressionError(
                message=f"Failed to decompress gzip data: {exc}",
            ) from None
        return bytes(output)


class LengthPrefixTransform:
    """Unsigned integer length-prefix framing transform.

    Wire format: `uint(width, endian)(len(data)) || data`.

    Args:
        width: Byte width of the length prefix (`2`, `4`, or `8`).
        endian: Byte order (`"big"` or `"little"`).

    Raises:
        InvalidCryptoParameterError: If `width` or `endian` is not supported.
    """

    def __init__(
        self,
        width: Literal[2, 4, 8] = 4,
        endian: Literal["big", "little"] = "big",
    ):
        _validate_non_bool_int(value=width, parameter_name="width")
        fmt = _LENGTH_PREFIX_FORMATS.get((width, endian))
        if fmt is None:
            raise InvalidCryptoParameterError(
                message=(
                    "Length prefix requires 'width' in (2, 4, 8) and "
                    "'endian' in ('big', 'little')."
                ),
            )
        self.width = width
        self.endian = endian
        self._format = fmt
        self._max_payload_length = (1 << (8 * width)) - 1

    def forward(self, data: bytes) -> bytes:
        """Prepends the unsigned length prefix to `data`.

        Raises:
            FramingError: If `len(data)` exceeds the maximum representable length.
        """
        if len(data) > self._max_payload_length:
            raise FramingError(
                message=(
                    f"Payload length {len(data)} exceeds the {self.width}-byte "
                    f"length prefix maximum of {self._max_payload_length} bytes."
                ),
            )
        return struct.pack(self._format, len(data)) + data

    def reverse(self, data: bytes) -> bytes:
        """Strips and validates the length prefix on `data`.

        Raises:
            FramingError: If `data` is shorter than the prefix or its body length
                does not exactly match the declared prefix.
        """
        if len(data) < self.width:
            raise FramingError(
                message=(
                    f"Input length {len(data)} is shorter than the "
                    f"{self.width}-byte length prefix."
                ),
            )
        (expected_length,) = struct.unpack(self._format, data[: self.width])
        payload = data[self.width :]
        if len(payload) != expected_length:
            raise FramingError(
                message=(
                    f"Length prefix declared {expected_length} bytes, "
                    f"but received {len(payload)} bytes."
                ),
            )
        return payload


class PrependAppendTransform:
    """Static prefix and suffix framing transform.

    Wire format: `prefix || data || suffix`.

    Args:
        prefix: Bytes prepended on `forward()` and required on `reverse()`.
        suffix: Bytes appended on `forward()` and required on `reverse()`.

    Raises:
        InvalidCryptoParameterError: If `prefix` or `suffix` is not `bytes`.
    """

    def __init__(self, prefix: bytes = b"", suffix: bytes = b""):
        _validate_bytes_input(data=prefix, parameter_name="prefix")
        _validate_bytes_input(data=suffix, parameter_name="suffix")
        self.prefix = prefix
        self.suffix = suffix

    def forward(self, data: bytes) -> bytes:
        """Wraps `data` with `prefix` and `suffix`."""
        return self.prefix + data + self.suffix

    def reverse(self, data: bytes) -> bytes:
        """Verifies and strips `prefix` and `suffix` from `data`.

        Raises:
            FramingError: If `data` is too short or does not start with `prefix`
                and end with `suffix`.
        """
        prefix_len = len(self.prefix)
        suffix_len = len(self.suffix)
        if len(data) < prefix_len + suffix_len:
            raise FramingError(
                message="Input is shorter than the required prefix and suffix.",
            )
        if not data.startswith(self.prefix):
            raise FramingError(message="Input does not start with the expected prefix.")
        if suffix_len and not data.endswith(self.suffix):
            raise FramingError(message="Input does not end with the expected suffix.")
        end = len(data) - suffix_len
        return data[prefix_len:end]


class Pkcs7PaddingTransform:
    """PKCS#7 block padding transform.

    Args:
        block_size: Block size in bytes between `1` and `255` inclusive.

    Raises:
        InvalidCryptoParameterError: If `block_size` is outside `[1, 255]`.
    """

    def __init__(self, block_size: int = 16):
        _validate_non_bool_int(value=block_size, parameter_name="block_size")
        if block_size < 1 or block_size > 255:
            raise InvalidCryptoParameterError(
                message="PKCS#7 'block_size' must be between 1 and 255 bytes.",
            )
        self.block_size = block_size

    def forward(self, data: bytes) -> bytes:
        """Applies PKCS#7 padding to `data`."""
        pad_len = self.block_size - (len(data) % self.block_size)
        return data + bytes([pad_len]) * pad_len

    def reverse(self, data: bytes) -> bytes:
        """Validates and removes PKCS#7 padding from `data`.

        Raises:
            FramingError: If `data` is empty, not block-aligned, or has invalid padding.
        """
        if not data or len(data) % self.block_size != 0:
            raise FramingError(
                message="PKCS#7 padded input must be non-empty and block-aligned.",
            )
        pad_len = data[-1]
        if pad_len < 1 or pad_len > self.block_size:
            raise FramingError(message="Invalid PKCS#7 padding.")
        expected = bytes([pad_len]) * pad_len
        if not hmac.compare_digest(data[-pad_len:], expected):
            raise FramingError(message="Invalid PKCS#7 padding.")
        return data[:-pad_len]
