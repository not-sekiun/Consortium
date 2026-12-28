import os
from collections.abc import AsyncIterator

import pytest

from consortium.framework.crypto import (
    ChunkedAeadAlgorithm,
    DecryptionError,
    FramingError,
    InvalidCryptoParameterError,
    decrypt_stream,
    encrypt_stream,
    generate_symmetric_key,
)


async def _iter_chunks(data: bytes, piece_size: int) -> AsyncIterator[bytes]:
    if not data:
        return
    for offset in range(0, len(data), piece_size):
        yield data[offset : offset + piece_size]


async def _iter_frames(frames: list[bytes]) -> AsyncIterator[bytes]:
    for frame in frames:
        yield frame


async def _collect(stream: AsyncIterator[bytes]) -> bytes:
    parts = [chunk async for chunk in stream]
    return b"".join(parts)


@pytest.mark.anyio
@pytest.mark.parametrize(
    "algorithm",
    [ChunkedAeadAlgorithm.AES_GCM, ChunkedAeadAlgorithm.CHACHA20_POLY1305],
)
@pytest.mark.parametrize(
    ("plaintext_len", "chunk_size", "transport_piece_size"),
    [
        (0, 64, 16),
        (1, 64, 1),
        (64, 64, 7),  # Exact single-chunk boundary
        (128, 64, 3),  # Exact multi-chunk boundary, arbitrary tiny re-chunking
        (500, 64, 17),  # Multiple chunks + partial final chunk
    ],
)
async def test_streaming_aead_round_trip_with_arbitrary_rechunking(
    algorithm,
    plaintext_len,
    chunk_size,
    transport_piece_size,
):
    key = generate_symmetric_key(length=32)
    plaintext = os.urandom(plaintext_len)
    aad = b"stage-42"

    encrypted = await _collect(
        stream=encrypt_stream(
            chunks=_iter_chunks(data=plaintext, piece_size=29),
            key=key,
            algorithm=algorithm,
            chunk_size=chunk_size,
            aad=aad,
        ),
    )

    decrypted = await _collect(
        stream=decrypt_stream(
            chunks=_iter_chunks(data=encrypted, piece_size=transport_piece_size),
            key=key,
            algorithm=algorithm,
            max_chunk_size=chunk_size,
            aad=aad,
        ),
    )
    assert decrypted == plaintext


@pytest.mark.anyio
async def test_streaming_aead_rejects_reordering_truncation_trailing_and_tampering():
    key = generate_symmetric_key(length=32)
    plaintext = os.urandom(200)
    frames = [
        frame
        async for frame in encrypt_stream(
            chunks=_iter_chunks(data=plaintext, piece_size=50),
            key=key,
            algorithm=ChunkedAeadAlgorithm.AES_GCM,
            chunk_size=64,
            aad=b"ctx",
        )
    ]
    # Header + 4 frames (64, 64, 64, 8).
    assert len(frames) == 5
    header, f0, f1, f2, f3 = frames

    # Reordered data frames -> DecryptionError.
    with pytest.raises(DecryptionError):
        await _collect(
            stream=decrypt_stream(
                chunks=_iter_frames(frames=[header, f1, f0, f2, f3]),
                key=key,
                aad=b"ctx",
            ),
        )

    # Truncated before final frame -> FramingError.
    with pytest.raises(FramingError):
        await _collect(
            stream=decrypt_stream(
                chunks=_iter_frames(frames=[header, f0, f1]),
                key=key,
                aad=b"ctx",
            ),
        )

    # Trailing bytes after final frame -> FramingError.
    with pytest.raises(FramingError):
        await _collect(
            stream=decrypt_stream(
                chunks=_iter_frames(frames=[header, f0, f1, f2, f3, b"extra"]),
                key=key,
                aad=b"ctx",
            ),
        )

    # Wrong AAD -> DecryptionError.
    with pytest.raises(DecryptionError):
        await _collect(
            stream=decrypt_stream(
                chunks=_iter_frames(frames=frames),
                key=key,
                aad=b"wrong-ctx",
            ),
        )

    # Wrong key -> DecryptionError.
    with pytest.raises(DecryptionError):
        await _collect(
            stream=decrypt_stream(
                chunks=_iter_frames(frames=frames),
                key=generate_symmetric_key(length=32),
                aad=b"ctx",
            ),
        )

    # Modified nonce prefix in header -> DecryptionError (header is in chunk AAD).
    bad_header = header[:-1] + bytes([header[-1] ^ 0x01])
    with pytest.raises(DecryptionError):
        await _collect(
            stream=decrypt_stream(
                chunks=_iter_frames(frames=[bad_header, f0, f1, f2, f3]),
                key=key,
                aad=b"ctx",
            ),
        )

    # Algorithm mismatch in header -> FramingError.
    with pytest.raises(FramingError):
        await _collect(
            stream=decrypt_stream(
                chunks=_iter_frames(frames=frames),
                key=key,
                algorithm=ChunkedAeadAlgorithm.CHACHA20_POLY1305,
                aad=b"ctx",
            ),
        )

    # Invalid magic -> FramingError.
    with pytest.raises(FramingError):
        await _collect(
            stream=decrypt_stream(
                chunks=_iter_frames(frames=[b"XXXX" + header[4:], f0]),
                key=key,
                aad=b"ctx",
            ),
        )

    # max_chunk_size exceeded -> FramingError.
    with pytest.raises(FramingError):
        await _collect(
            stream=decrypt_stream(
                chunks=_iter_frames(frames=frames),
                key=key,
                max_chunk_size=32,
                aad=b"ctx",
            ),
        )


def test_streaming_aead_eager_parameter_validation():
    key = generate_symmetric_key(length=32)

    with pytest.raises(InvalidCryptoParameterError):
        encrypt_stream(chunks=_iter_frames(frames=[]), key=b"bad")
    with pytest.raises(InvalidCryptoParameterError):
        encrypt_stream(chunks=_iter_frames(frames=[]), key=key, chunk_size=0)
    with pytest.raises(InvalidCryptoParameterError):
        encrypt_stream(chunks=_iter_frames(frames=[]), key=key, chunk_size=2**31)
    with pytest.raises(InvalidCryptoParameterError):
        decrypt_stream(chunks=_iter_frames(frames=[]), key=key, max_chunk_size=-1)
    with pytest.raises(InvalidCryptoParameterError):
        decrypt_stream(
            chunks=_iter_frames(frames=[]),
            key=generate_symmetric_key(length=16),
            algorithm=ChunkedAeadAlgorithm.CHACHA20_POLY1305,
        )
