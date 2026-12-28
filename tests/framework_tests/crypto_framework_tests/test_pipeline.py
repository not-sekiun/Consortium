import base64

import pytest
from pydantic import ValidationError

from consortium.framework.crypto import (
    AesCbcHmacStepModel,
    AesGcmStepModel,
    AesGcmTransform,
    Base32StepModel,
    Base64StepModel,
    Base64Transform,
    ChaCha20Poly1305StepModel,
    DecryptionError,
    EncodingError,
    GzipStepModel,
    HexStepModel,
    InvalidCryptoParameterError,
    LengthPrefixStepModel,
    PipelineSpecError,
    PipelineSpecModel,
    Pkcs7PaddingStepModel,
    PrependAppendStepModel,
    PrependAppendTransform,
    TransformPipeline,
    XorStepModel,
    ZlibStepModel,
    ZlibTransform,
    generate_symmetric_key,
)


class _ReverseBytesTransform:
    def forward(self, data: bytes) -> bytes:
        return data[::-1]

    def reverse(self, data: bytes) -> bytes:
        return data[::-1]


def test_transform_pipeline_pack_unpack_and_aad():
    key = generate_symmetric_key(length=32)
    pipeline = TransformPipeline(
        transforms=[
            ZlibTransform(level=6, max_decompressed_size=4096),
            AesGcmTransform(key=key),
            Base64Transform(url_safe=True, strip_padding=True),
            PrependAppendTransform(prefix=b"var _p='", suffix=b"';"),
        ],
    )

    wire = pipeline.pack(data=b"hello world" * 10, aad=b"agent-123")
    assert wire.startswith(b"var _p='")
    assert wire.endswith(b"';")
    assert pipeline.unpack(data=wire, aad=b"agent-123") == b"hello world" * 10

    with pytest.raises(DecryptionError):
        pipeline.unpack(data=wire, aad=b"wrong-agent")


def test_transform_pipeline_empty_custom_and_compose():
    empty = TransformPipeline(transforms=[])
    assert empty.pack(data=b"raw") == b"raw"
    assert empty.unpack(data=b"raw") == b"raw"

    first = TransformPipeline(transforms=[_ReverseBytesTransform()])
    second = TransformPipeline(transforms=[Base64Transform()])
    combined = first.compose(other=second)

    assert len(combined.transforms) == 2
    packed = combined.pack(data=b"abcdef")
    assert packed == base64.b64encode(b"fedcba")
    assert combined.unpack(data=packed) == b"abcdef"

    with pytest.raises(InvalidCryptoParameterError):
        TransformPipeline(transforms=[object()])  # ty: ignore[invalid-argument-type]


def test_transform_pipeline_text_and_json_helpers():
    pipeline = TransformPipeline(
        transforms=[
            AesGcmTransform(key=generate_symmetric_key(length=32)),
            Base64Transform(url_safe=True),
        ],
    )

    packed_text = pipeline.pack_text(text="consortium-utf8-\u00e9", aad=b"ctx")
    assert (
        pipeline.unpack_text(data=packed_text, aad=b"ctx") == "consortium-utf8-\u00e9"
    )

    payload = {"task_id": "abc", "args": [1, True, None], "nested": {"k": "v"}}
    packed_json = pipeline.pack_json(value=payload, aad=b"ctx")
    assert pipeline.unpack_json(data=packed_json, aad=b"ctx") == payload

    # Invalid UTF-8 on unpack_text -> EncodingError.
    raw_invalid_utf8 = pipeline.pack(data=b"\xff\xfe\xfd")
    with pytest.raises(EncodingError):
        pipeline.unpack_text(data=raw_invalid_utf8)

    # Invalid JSON on unpack_json -> EncodingError.
    raw_invalid_json = pipeline.pack(data=b"{not-json")
    with pytest.raises(EncodingError):
        pipeline.unpack_json(data=raw_invalid_json)

    # Non-JSON-serializable value on pack_json -> EncodingError.
    with pytest.raises(EncodingError):
        pipeline.pack_json(value={"bad": object()})


def test_pipeline_spec_json_round_trip_and_all_step_types():
    keys = {
        "aes": generate_symmetric_key(length=32),
        "chacha": generate_symmetric_key(length=32),
        "cbc_enc": generate_symmetric_key(length=16),
        "cbc_mac": generate_symmetric_key(length=32),
        "xor": b"xor-key",
    }

    spec = PipelineSpecModel(
        steps=[
            Pkcs7PaddingStepModel(block_size=16),
            ZlibStepModel(level=6, max_decompressed_size=65536),
            GzipStepModel(level=6, max_decompressed_size=65536),
            XorStepModel(key_ref="xor"),
            AesGcmStepModel(key_ref="aes"),
            ChaCha20Poly1305StepModel(key_ref="chacha"),
            AesCbcHmacStepModel(encryption_key_ref="cbc_enc", mac_key_ref="cbc_mac"),
            LengthPrefixStepModel(width=4, endian="big"),
            Base32StepModel(strip_padding=True, lowercase=True),
            Base64StepModel(url_safe=True, strip_padding=True),
            HexStepModel(uppercase=True),
            PrependAppendStepModel(
                prefix_b64=base64.b64encode(b"PRE:").decode("ascii"),
                suffix_b64=base64.b64encode(b":SUF").decode("ascii"),
            ),
        ],
    )

    assert spec.referenced_key_refs() == frozenset(keys.keys())

    # Round-trip the spec through JSON before building.
    reloaded = PipelineSpecModel.model_validate_json(spec.model_dump_json())
    pipeline = reloaded.build_pipeline(resolve_key=keys.__getitem__)

    original = b"full multi-layer spec round-trip payload"
    packed = pipeline.pack(data=original, aad=b"aad-check")
    assert packed.startswith(b"PRE:")
    assert packed.endswith(b":SUF")
    assert pipeline.unpack(data=packed, aad=b"aad-check") == original


def test_pipeline_spec_validation_and_key_resolution_errors():
    # Keyless spec builds without a resolver.
    keyless = PipelineSpecModel(steps=[Base64StepModel(), HexStepModel()])
    assert keyless.referenced_key_refs() == frozenset()
    pipeline = keyless.build_pipeline()
    assert pipeline.unpack(data=pipeline.pack(data=b"abc")) == b"abc"

    # Key-bearing spec without resolver -> PipelineSpecError.
    keyed = PipelineSpecModel(steps=[AesGcmStepModel(key_ref="missing")])
    with pytest.raises(PipelineSpecError):
        keyed.build_pipeline()

    # Unknown key_ref -> PipelineSpecError.
    with pytest.raises(PipelineSpecError):
        keyed.build_pipeline(resolve_key={}.__getitem__)

    # Non-bytes returned by resolver -> PipelineSpecError.
    with pytest.raises(PipelineSpecError):
        keyed.build_pipeline(resolve_key=lambda ref: "not-bytes")  # ty: ignore[invalid-argument-type]

    # Wrong key length -> InvalidCryptoParameterError.
    with pytest.raises(InvalidCryptoParameterError):
        keyed.build_pipeline(resolve_key=lambda ref: b"too-short")

    # Unknown step type, extra field, and bad prefix_b64 fail Pydantic validation.
    with pytest.raises(ValidationError):
        PipelineSpecModel.model_validate({"steps": [{"type": "unknown_step"}]})
    with pytest.raises(ValidationError):
        PipelineSpecModel.model_validate(
            {"steps": [{"type": "base64", "unknown_field": True}]}
        )
    with pytest.raises(ValidationError):
        PrependAppendStepModel(prefix_b64="!!!not-base64!!!")
