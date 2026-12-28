import os
import zlib

import pytest

from consortium.framework.crypto import (
    AesCbcHmacTransform,
    AesGcmTransform,
    Base32Transform,
    Base64Transform,
    ChaCha20Poly1305Transform,
    CompressionError,
    DecompressionLimitExceededError,
    DecryptionError,
    EncodingError,
    FramingError,
    GzipTransform,
    HexTransform,
    InvalidCryptoParameterError,
    LengthPrefixTransform,
    Pkcs7PaddingTransform,
    PrependAppendTransform,
    XorTransform,
    ZlibTransform,
    generate_symmetric_key,
)


def _aead_factories():
    return [
        pytest.param(
            lambda: AesGcmTransform(key=generate_symmetric_key(length=16)),
            id="aes-128-gcm",
        ),
        pytest.param(
            lambda: AesGcmTransform(key=generate_symmetric_key(length=24)),
            id="aes-192-gcm",
        ),
        pytest.param(
            lambda: AesGcmTransform(key=generate_symmetric_key(length=32)),
            id="aes-256-gcm",
        ),
        pytest.param(
            lambda: ChaCha20Poly1305Transform(key=generate_symmetric_key(length=32)),
            id="chacha20-poly1305",
        ),
        pytest.param(
            lambda: AesCbcHmacTransform(
                encryption_key=generate_symmetric_key(length=32),
                mac_key=generate_symmetric_key(length=32),
            ),
            id="aes-256-cbc-hmac",
        ),
        pytest.param(
            lambda: AesCbcHmacTransform.from_master_key(
                master_key=generate_symmetric_key(length=32),
                key_size=16,
                salt=b"test-salt",
            ),
            id="aes-128-cbc-hmac-hkdf",
        ),
    ]


@pytest.mark.parametrize("make_transform", _aead_factories())
@pytest.mark.parametrize(
    "plaintext",
    [b"", b"a", b"hello consortium", bytes(range(256)), os.urandom(4096)],
)
def test_aead_transforms_round_trip(make_transform, plaintext):
    transform = make_transform()
    ciphertext = transform.forward(data=plaintext, aad=b"agent-1")
    assert transform.reverse(data=ciphertext, aad=b"agent-1") == plaintext


@pytest.mark.parametrize("make_transform", _aead_factories())
def test_aead_transforms_use_fresh_randomness_and_reject_tampering(make_transform):
    transform = make_transform()
    plaintext = b"sensitive task payload"
    aad = b"session-42"

    ct1 = transform.forward(data=plaintext, aad=aad)
    ct2 = transform.forward(data=plaintext, aad=aad)
    assert ct1 != ct2

    # Wrong AAD fails authentication.
    with pytest.raises(DecryptionError):
        transform.reverse(data=ct1, aad=b"session-99")
    with pytest.raises(DecryptionError):
        transform.reverse(data=ct1)

    # Flipping a byte at start (nonce/IV), middle (ciphertext), or end (tag) fails.
    for index in (0, len(ct1) // 2, len(ct1) - 1):
        tampered = bytearray(ct1)
        tampered[index] ^= 0x01
        with pytest.raises(DecryptionError):
            transform.reverse(data=bytes(tampered), aad=aad)

    # Truncated input fails.
    with pytest.raises(DecryptionError):
        transform.reverse(data=ct1[:10], aad=aad)

    # Different key fails.
    other = make_transform()
    with pytest.raises(DecryptionError):
        other.reverse(data=ct1, aad=aad)


def test_aead_invalid_key_parameters_and_redacted_repr():
    secret_key = b"K" * 32
    aes = AesGcmTransform(key=secret_key)
    chacha = ChaCha20Poly1305Transform(key=secret_key)
    cbc = AesCbcHmacTransform(encryption_key=secret_key, mac_key=b"M" * 32)
    assert "KKKK" not in repr(aes)
    assert "KKKK" not in repr(chacha)
    assert "KKKK" not in repr(cbc)
    assert "MMMM" not in repr(cbc)

    for bad_len in (0, 15, 17, 31, 33):
        with pytest.raises(InvalidCryptoParameterError):
            AesGcmTransform(key=b"\x00" * bad_len)
    with pytest.raises(InvalidCryptoParameterError):
        ChaCha20Poly1305Transform(key=b"\x00" * 16)
    with pytest.raises(InvalidCryptoParameterError):
        AesCbcHmacTransform(encryption_key=b"\x00" * 15, mac_key=b"\x01" * 32)
    with pytest.raises(InvalidCryptoParameterError):
        AesCbcHmacTransform(encryption_key=b"\x00" * 16, mac_key=b"\x01" * 15)
    with pytest.raises(InvalidCryptoParameterError):
        AesCbcHmacTransform.from_master_key(master_key=b"short", key_size=32)
    with pytest.raises(InvalidCryptoParameterError):
        AesCbcHmacTransform.from_master_key(master_key=b"\x00" * 32, key_size=20)


def test_aes_cbc_hmac_from_master_key_is_deterministic():
    master = generate_symmetric_key(length=32)
    t1 = AesCbcHmacTransform.from_master_key(
        master_key=master,
        key_size=32,
        salt=b"salt",
    )
    t2 = AesCbcHmacTransform.from_master_key(
        master_key=master,
        key_size=32,
        salt=b"salt",
    )
    ct = t1.forward(data=b"round-trip", aad=b"meta")
    assert t2.reverse(data=ct, aad=b"meta") == b"round-trip"


def test_xor_transform_round_trip_including_multi_chunk_key_alignment():
    key = b"secret-xor-key-13"  # Length 17 does not divide 65536 chunk boundary.
    transform = XorTransform(key=key)
    assert "secret-xor-key" not in repr(transform)

    # Empty, small, and >2 chunk sizes to verify key offset rotation across chunks.
    for data in (b"", b"hello", os.urandom(150_000)):
        encoded = transform.forward(data=data)
        if data:
            assert encoded != data
        assert transform.reverse(data=encoded) == data

    # Verify exact byte-by-byte XOR semantics across a chunk boundary.
    sample = os.urandom(70_000)
    expected = bytes(b ^ key[i % len(key)] for i, b in enumerate(sample))
    assert transform.forward(data=sample) == expected

    with pytest.raises(InvalidCryptoParameterError):
        XorTransform(key=b"")


@pytest.mark.parametrize("url_safe", [False, True])
@pytest.mark.parametrize("strip_padding", [False, True])
@pytest.mark.parametrize("payload", [b"", b"a", b"ab", b"abc", b"\xfb\xff\xfe\x00"])
def test_base64_transform_round_trip(url_safe, strip_padding, payload):
    transform = Base64Transform(url_safe=url_safe, strip_padding=strip_padding)
    encoded = transform.forward(data=payload)
    if strip_padding:
        assert b"=" not in encoded
    if url_safe:
        assert b"+" not in encoded
        assert b"/" not in encoded
    assert transform.reverse(data=encoded) == payload


def test_base64_transform_strict_validation():
    std = Base64Transform(url_safe=False, strip_padding=False)
    url = Base64Transform(url_safe=True, strip_padding=True)

    with pytest.raises(EncodingError):
        std.reverse(data=b"not valid base64!!!")
    # Standard alphabet chars rejected when url_safe=True.
    with pytest.raises(EncodingError):
        url.reverse(data=b"++//")
    # Invalid unpadded length (len % 4 == 1).
    with pytest.raises(EncodingError):
        url.reverse(data=b"A")


@pytest.mark.parametrize("strip_padding", [False, True])
@pytest.mark.parametrize("lowercase", [False, True])
@pytest.mark.parametrize(
    "payload", [b"", b"f", b"fo", b"foo", b"foob", b"fooba", b"foobar"]
)
def test_base32_transform_round_trip(strip_padding, lowercase, payload):
    transform = Base32Transform(strip_padding=strip_padding, lowercase=lowercase)
    encoded = transform.forward(data=payload)
    if strip_padding:
        assert b"=" not in encoded
    if lowercase:
        assert encoded == encoded.lower()
    assert transform.reverse(data=encoded) == payload


def test_base32_transform_validation_and_case_handling():
    lower = Base32Transform(strip_padding=True, lowercase=True)
    # Lowercase mode accepts mixed/uppercase DNS-style input.
    encoded = lower.forward(data=b"dns-beacon")
    assert lower.reverse(data=encoded.upper()) == b"dns-beacon"

    strict_upper = Base32Transform(strip_padding=False, lowercase=False)
    with pytest.raises(EncodingError):
        strict_upper.reverse(data=b"mzxw6===")
    with pytest.raises(EncodingError):
        lower.reverse(data=b"A")  # Invalid remainder 1
    with pytest.raises(EncodingError):
        lower.reverse(data=b"0189")  # Non-Base32 digits


@pytest.mark.parametrize("uppercase", [False, True])
def test_hex_transform_round_trip_and_strict_validation(uppercase):
    transform = HexTransform(uppercase=uppercase)
    data = b"\x00\xab\xcd\xff"
    encoded = transform.forward(data=data)
    assert encoded == (b"00ABCDFF" if uppercase else b"00abcdff")
    assert transform.reverse(data=encoded) == data

    # Odd length, whitespace, and non-hex rejected strictly.
    for bad in (b"abc", b"00 ab", b"00\nab", b"zzzz"):
        with pytest.raises(EncodingError):
            transform.reverse(data=bad)


@pytest.mark.parametrize("cls", [ZlibTransform, GzipTransform])
def test_compression_transforms_round_trip_and_limits(cls):
    transform = cls(level=6, max_decompressed_size=1024)
    payload = b"compressible text " * 20
    compressed = transform.forward(data=payload)
    assert transform.reverse(data=compressed) == payload

    # Exact limit succeeds.
    exact = b"A" * 1024
    assert transform.reverse(data=transform.forward(data=exact)) == exact

    # Exceeding limit by 1 byte or via decompression bomb raises DecompressionLimitExceededError.
    over = b"A" * 1025
    with pytest.raises(DecompressionLimitExceededError) as exc_info:
        transform.reverse(data=transform.forward(data=over))
    assert exc_info.value.detail == {"max_decompressed_size": 1024}

    bomb = cls(level=9).forward(data=b"\x00" * (2 * 1024 * 1024))
    with pytest.raises(DecompressionLimitExceededError):
        transform.reverse(data=bomb)

    # Corrupt / truncated inputs raise CompressionError.
    with pytest.raises(CompressionError):
        transform.reverse(data=b"not compressed bytes")
    with pytest.raises(CompressionError):
        transform.reverse(data=compressed[:-4])


def test_compression_specific_guarantees():
    # Gzip uses deterministic mtime=0.
    gz = GzipTransform(level=6)
    assert gz.forward(data=b"deterministic") == gz.forward(data=b"deterministic")

    # Zlib rejects trailing garbage after valid stream.
    zl = ZlibTransform()
    valid = zlib.compress(b"hello")
    with pytest.raises(CompressionError):
        zl.reverse(data=valid + b"trailing")

    with pytest.raises(InvalidCryptoParameterError):
        ZlibTransform(level=10)
    with pytest.raises(InvalidCryptoParameterError):
        GzipTransform(level=-1)
    with pytest.raises(InvalidCryptoParameterError):
        ZlibTransform(max_decompressed_size=-1)


@pytest.mark.parametrize("width", [2, 4, 8])
@pytest.mark.parametrize("endian", ["big", "little"])
def test_length_prefix_transform_round_trip(width, endian):
    transform = LengthPrefixTransform(width=width, endian=endian)
    for payload in (b"", b"frame body"):
        framed = transform.forward(data=payload)
        assert len(framed) == width + len(payload)
        assert transform.reverse(data=framed) == payload


def test_length_prefix_transform_errors():
    u16 = LengthPrefixTransform(width=2, endian="big")
    with pytest.raises(FramingError):
        u16.forward(data=b"x" * 65536)

    framed = u16.forward(data=b"hello")
    with pytest.raises(FramingError):
        u16.reverse(data=b"\x00")  # Shorter than prefix
    with pytest.raises(FramingError):
        u16.reverse(data=framed[:-1])  # Truncated body
    with pytest.raises(FramingError):
        u16.reverse(data=framed + b"extra")  # Trailing byte

    with pytest.raises(InvalidCryptoParameterError):
        LengthPrefixTransform(width=3)  # ty: ignore[invalid-argument-type]
    with pytest.raises(InvalidCryptoParameterError):
        LengthPrefixTransform(endian="middle")  # ty: ignore[invalid-argument-type]


@pytest.mark.parametrize(
    ("prefix", "suffix"),
    [
        (b"GIF89a", b"\x00\x3b"),
        (b"var d='", b""),
        (b"", b"';"),
        (b"", b""),
    ],
)
def test_prepend_append_transform_round_trip(prefix, suffix):
    transform = PrependAppendTransform(prefix=prefix, suffix=suffix)
    for payload in (b"", b"payload-bytes"):
        framed = transform.forward(data=payload)
        assert transform.reverse(data=framed) == payload


def test_prepend_append_transform_errors():
    transform = PrependAppendTransform(prefix=b"HDR:", suffix=b":END")
    with pytest.raises(FramingError):
        transform.reverse(data=b"HDR:")
    with pytest.raises(FramingError):
        transform.reverse(data=b"BAD:body:END")
    with pytest.raises(FramingError):
        transform.reverse(data=b"HDR:body:BAD")


@pytest.mark.parametrize("block_size", [1, 8, 16, 255])
@pytest.mark.parametrize("length", [0, 1, 7, 8, 15, 16, 17])
def test_pkcs7_padding_transform_round_trip(block_size, length):
    transform = Pkcs7PaddingTransform(block_size=block_size)
    data = os.urandom(length)
    padded = transform.forward(data=data)
    assert len(padded) % block_size == 0
    assert len(padded) > len(data)
    assert transform.reverse(data=padded) == data


def test_pkcs7_padding_transform_errors():
    transform = Pkcs7PaddingTransform(block_size=16)
    with pytest.raises(FramingError):
        transform.reverse(data=b"")
    with pytest.raises(FramingError):
        transform.reverse(data=b"not-16-bytes")
    with pytest.raises(FramingError):
        transform.reverse(data=b"\x00" * 16)  # pad_len == 0
    with pytest.raises(FramingError):
        transform.reverse(data=b"A" * 15 + b"\x11")  # pad_len == 17 > 16
    with pytest.raises(FramingError):
        transform.reverse(data=b"A" * 13 + b"\x00\x03\x03")  # Corrupt pad byte

    for bad_size in (0, -1, 256):
        with pytest.raises(InvalidCryptoParameterError):
            Pkcs7PaddingTransform(block_size=bad_size)
