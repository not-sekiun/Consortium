import os
import struct
from collections.abc import AsyncIterable, AsyncIterator
from enum import StrEnum

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM, ChaCha20Poly1305

from consortium.framework.framework_exceptions.crypto_framework_exceptions import (
    DecryptionError,
    FramingError,
    InvalidCryptoParameterError,
)

_STREAM_MAGIC = b"CSAE"
_STREAM_VERSION = 1
_HEADER_SIZE = 14
_FRAME_HEADER_SIZE = 5
_NONCE_PREFIX_SIZE = 8
_AEAD_TAG_SIZE = 16
_FLAG_DATA = 0x00
_FLAG_FINAL = 0x01
_MAX_CHUNK_INDEX = 0xFFFFFFFF
# The most that the ciphers encrypt in one call.
_MAX_CHUNK_SIZE = 2**31 - 1


class ChunkedAeadAlgorithm(StrEnum):
    """Supported AEAD algorithms for chunked authenticated stream encryption."""

    AES_GCM = "aes_gcm"
    CHACHA20_POLY1305 = "chacha20_poly1305"


_ALGORITHM_IDS: dict[ChunkedAeadAlgorithm, int] = {
    ChunkedAeadAlgorithm.AES_GCM: 1,
    ChunkedAeadAlgorithm.CHACHA20_POLY1305: 2,
}


def _build_stream_cipher(
    key: bytes,
    algorithm: ChunkedAeadAlgorithm,
) -> tuple[AESGCM | ChaCha20Poly1305, int]:
    if not isinstance(key, bytes):
        raise InvalidCryptoParameterError(message="'key' must be bytes.")
    if algorithm == ChunkedAeadAlgorithm.AES_GCM:
        if len(key) not in (16, 24, 32):
            raise InvalidCryptoParameterError(
                message="AES-GCM key must be 16, 24, or 32 bytes long.",
            )
        return AESGCM(key), _ALGORITHM_IDS[algorithm]
    if algorithm == ChunkedAeadAlgorithm.CHACHA20_POLY1305:
        if len(key) != 32:
            raise InvalidCryptoParameterError(
                message="ChaCha20-Poly1305 key must be 32 bytes long.",
            )
        return ChaCha20Poly1305(key), _ALGORITHM_IDS[algorithm]
    raise InvalidCryptoParameterError(
        message=f"Unsupported chunked AEAD algorithm: '{algorithm}'.",
    )


def _chunk_nonce(nonce_prefix: bytes, chunk_index: int) -> bytes:
    if chunk_index > _MAX_CHUNK_INDEX:
        raise FramingError(
            message="Encrypted stream exceeded the maximum chunk sequence count.",
        )
    return nonce_prefix + struct.pack(">I", chunk_index)


def _chunk_aad(header: bytes, chunk_index: int, flags: int, aad: bytes) -> bytes:
    return header + struct.pack(">IB", chunk_index, flags) + aad


def encrypt_stream(
    chunks: AsyncIterable[bytes],
    key: bytes,
    algorithm: ChunkedAeadAlgorithm = ChunkedAeadAlgorithm.AES_GCM,
    chunk_size: int = 65536,
    aad: bytes = b"",
) -> AsyncIterator[bytes]:
    """Encrypts an async byte stream into authenticated, ordered chunks.

    Wire format:
      - Header (14 bytes): `b"CSAE" || version (1B) || alg_id (1B) || nonce_prefix (8B)`.
      - Repeating frames: `flags (1B: 0x00 data, 0x01 final) || ct_len (4B uint32 BE) || ct_with_tag`.
      - Per-chunk 12-byte nonce: `nonce_prefix || uint32_be(chunk_index)`.
      - Per-chunk AAD: `header || uint32_be(chunk_index) || flags || aad`.

    Args:
        chunks: Async iterable yielding plaintext byte chunks.
        key: Symmetric key bytes valid for `algorithm`.
        algorithm: AEAD algorithm to use.
        chunk_size: Plaintext chunk size in bytes, from 1 to `2**31 - 1`.
        aad: Optional associated authenticated data bound to every chunk.

    Returns:
        Async iterator yielding the header followed by encrypted chunk frames.

    Raises:
        InvalidCryptoParameterError: If `key`, `algorithm`, `chunk_size`, or `aad` is
            invalid.
        FramingError: If the stream exceeds `2**32` chunks.
    """
    cipher, alg_id = _build_stream_cipher(key=key, algorithm=algorithm)
    if (
        isinstance(chunk_size, bool)
        or not isinstance(chunk_size, int)
        or not 0 < chunk_size <= _MAX_CHUNK_SIZE
    ):
        raise InvalidCryptoParameterError(
            message=f"'chunk_size' must be an integer from 1 to {_MAX_CHUNK_SIZE}.",
        )
    if not isinstance(aad, bytes):
        raise InvalidCryptoParameterError(message="'aad' must be bytes.")

    async def _encrypt() -> AsyncIterator[bytes]:
        nonce_prefix = os.urandom(_NONCE_PREFIX_SIZE)
        header = (
            _STREAM_MAGIC + struct.pack(">BB", _STREAM_VERSION, alg_id) + nonce_prefix
        )
        yield header

        buffer = bytearray()
        chunk_index = 0

        async for raw_chunk in chunks:
            if not raw_chunk:
                continue
            buffer.extend(raw_chunk)
            # Emit non-final frames only when strictly more than chunk_size bytes are
            # buffered so the final chunk always carries the trailing bytes without an
            # extra empty frame on exact-multiple inputs.
            while len(buffer) > chunk_size:
                plaintext_piece = bytes(buffer[:chunk_size])
                del buffer[:chunk_size]
                nonce = _chunk_nonce(
                    nonce_prefix=nonce_prefix,
                    chunk_index=chunk_index,
                )
                frame_aad = _chunk_aad(
                    header=header,
                    chunk_index=chunk_index,
                    flags=_FLAG_DATA,
                    aad=aad,
                )
                ciphertext = cipher.encrypt(nonce, plaintext_piece, frame_aad)
                yield struct.pack(">BI", _FLAG_DATA, len(ciphertext)) + ciphertext
                chunk_index += 1

        final_plaintext = bytes(buffer)
        nonce = _chunk_nonce(nonce_prefix=nonce_prefix, chunk_index=chunk_index)
        frame_aad = _chunk_aad(
            header=header,
            chunk_index=chunk_index,
            flags=_FLAG_FINAL,
            aad=aad,
        )
        final_ciphertext = cipher.encrypt(nonce, final_plaintext, frame_aad)
        yield struct.pack(">BI", _FLAG_FINAL, len(final_ciphertext)) + final_ciphertext

    return _encrypt()


def decrypt_stream(
    chunks: AsyncIterable[bytes],
    key: bytes,
    algorithm: ChunkedAeadAlgorithm = ChunkedAeadAlgorithm.AES_GCM,
    max_chunk_size: int | None = None,
    aad: bytes = b"",
) -> AsyncIterator[bytes]:
    """Decrypts and authenticates an async byte stream produced by `encrypt_stream()`.

    Handles arbitrary transport chunk boundaries and detects chunk reordering,
    modification, truncation, and trailing bytes after the final chunk.

    Args:
        chunks: Async iterable yielding encrypted stream bytes.
        key: Symmetric key bytes valid for `algorithm`.
        algorithm: Expected AEAD algorithm.
        max_chunk_size: Optional upper bound in bytes on any single decrypted chunk.
            Defaults to `None` (unbounded). Set an explicit cap when reading from
            untrusted sources.
        aad: Associated authenticated data matching the `encrypt_stream()` call.

    Returns:
        Async iterator yielding decrypted plaintext byte chunks.

    Raises:
        InvalidCryptoParameterError: If `key`, `algorithm`, `max_chunk_size`, or `aad`
            is invalid.
        FramingError: If the header is invalid, a frame exceeds `max_chunk_size`, the
            stream is truncated, or trailing bytes appear after the final chunk.
        DecryptionError: If any chunk fails AEAD authentication.
    """
    cipher, expected_alg_id = _build_stream_cipher(key=key, algorithm=algorithm)
    if max_chunk_size is not None:
        if (
            isinstance(max_chunk_size, bool)
            or not isinstance(max_chunk_size, int)
            or max_chunk_size < 0
        ):
            raise InvalidCryptoParameterError(
                message="'max_chunk_size' must be a non-negative integer or None.",
            )
    if not isinstance(aad, bytes):
        raise InvalidCryptoParameterError(message="'aad' must be bytes.")

    async def _decrypt() -> AsyncIterator[bytes]:
        buffer = bytearray()
        header: bytes | None = None
        nonce_prefix = b""
        chunk_index = 0
        finished = False

        async for raw_chunk in chunks:
            if not raw_chunk:
                continue
            if finished:
                raise FramingError(
                    message="Unexpected trailing bytes after final encrypted chunk.",
                )
            buffer.extend(raw_chunk)

            if header is None:
                if len(buffer) < _HEADER_SIZE:
                    continue
                header = bytes(buffer[:_HEADER_SIZE])
                del buffer[:_HEADER_SIZE]
                magic = header[:4]
                version, alg_id = struct.unpack(">BB", header[4:6])
                if magic != _STREAM_MAGIC:
                    raise FramingError(message="Invalid encrypted stream header magic.")
                if version != _STREAM_VERSION:
                    raise FramingError(
                        message=f"Unsupported encrypted stream version: {version}.",
                    )
                if alg_id != expected_alg_id:
                    raise FramingError(
                        message="Encrypted stream algorithm does not match expected algorithm.",
                    )
                nonce_prefix = header[6:_HEADER_SIZE]

            while len(buffer) >= _FRAME_HEADER_SIZE:
                flags, ct_len = struct.unpack(">BI", buffer[:_FRAME_HEADER_SIZE])
                if flags not in (_FLAG_DATA, _FLAG_FINAL):
                    raise FramingError(
                        message=f"Invalid encrypted chunk flag: {flags:#x}.",
                    )
                if ct_len < _AEAD_TAG_SIZE:
                    raise FramingError(
                        message="Encrypted chunk length is smaller than the AEAD tag size.",
                    )
                plaintext_len = ct_len - _AEAD_TAG_SIZE
                if max_chunk_size is not None and plaintext_len > max_chunk_size:
                    raise FramingError(
                        message=(
                            f"Encrypted chunk size {plaintext_len} exceeds the "
                            f"configured maximum of {max_chunk_size} bytes."
                        ),
                    )
                frame_total = _FRAME_HEADER_SIZE + ct_len
                if len(buffer) < frame_total:
                    break
                ciphertext = bytes(buffer[_FRAME_HEADER_SIZE:frame_total])
                del buffer[:frame_total]

                nonce = _chunk_nonce(
                    nonce_prefix=nonce_prefix,
                    chunk_index=chunk_index,
                )
                frame_aad = _chunk_aad(
                    header=header,
                    chunk_index=chunk_index,
                    flags=flags,
                    aad=aad,
                )
                try:
                    plaintext = cipher.decrypt(nonce, ciphertext, frame_aad)
                except InvalidTag:
                    raise DecryptionError() from None

                chunk_index += 1
                if plaintext:
                    yield plaintext
                if flags == _FLAG_FINAL:
                    finished = True
                    if buffer:
                        raise FramingError(
                            message="Unexpected trailing bytes after final encrypted chunk.",
                        )
                    break

        if header is None or not finished:
            raise FramingError(message="Truncated encrypted stream.")

    return _decrypt()
