import base64
import binascii
from collections.abc import Callable, Sequence
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator
from pydantic_core import PydanticSerializationError, from_json, to_json

from consortium.framework.crypto.transforms import (
    AesCbcHmacTransform,
    AesGcmTransform,
    Base32Transform,
    Base64Transform,
    BaseAeadTransform,
    ChaCha20Poly1305Transform,
    GzipTransform,
    HexTransform,
    LengthPrefixTransform,
    Pkcs7PaddingTransform,
    PrependAppendTransform,
    Transform,
    XorTransform,
    ZlibTransform,
)
from consortium.framework.framework_exceptions.crypto_framework_exceptions import (
    EncodingError,
    InvalidCryptoParameterError,
    PipelineSpecError,
)


def _validate_base64_str(value: str) -> str:
    if not value:
        return value
    try:
        base64.b64decode(value.encode("ascii"), validate=True)
    except (UnicodeEncodeError, binascii.Error, ValueError) as exc:
        raise ValueError(f"Must be valid Base64: {exc}") from None
    return value


class _BaseStepModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AesGcmStepModel(_BaseStepModel):
    """Declarative step specification for `AesGcmTransform`."""

    type: Literal["aes_gcm"] = "aes_gcm"
    key_ref: str = Field(min_length=1)


class ChaCha20Poly1305StepModel(_BaseStepModel):
    """Declarative step specification for `ChaCha20Poly1305Transform`."""

    type: Literal["chacha20_poly1305"] = "chacha20_poly1305"
    key_ref: str = Field(min_length=1)


class AesCbcHmacStepModel(_BaseStepModel):
    """Declarative step specification for `AesCbcHmacTransform`."""

    type: Literal["aes_cbc_hmac"] = "aes_cbc_hmac"
    encryption_key_ref: str = Field(min_length=1)
    mac_key_ref: str = Field(min_length=1)


class XorStepModel(_BaseStepModel):
    """Declarative step specification for `XorTransform`."""

    type: Literal["xor"] = "xor"
    key_ref: str = Field(min_length=1)


class Base64StepModel(_BaseStepModel):
    """Declarative step specification for `Base64Transform`."""

    type: Literal["base64"] = "base64"
    url_safe: bool = False
    strip_padding: bool = False


class Base32StepModel(_BaseStepModel):
    """Declarative step specification for `Base32Transform`."""

    type: Literal["base32"] = "base32"
    strip_padding: bool = False
    lowercase: bool = False


class HexStepModel(_BaseStepModel):
    """Declarative step specification for `HexTransform`."""

    type: Literal["hex"] = "hex"
    uppercase: bool = False


class ZlibStepModel(_BaseStepModel):
    """Declarative step specification for `ZlibTransform`."""

    type: Literal["zlib"] = "zlib"
    level: int = Field(default=6, ge=-1, le=9)
    max_decompressed_size: int | None = Field(default=None, ge=0)


class GzipStepModel(_BaseStepModel):
    """Declarative step specification for `GzipTransform`."""

    type: Literal["gzip"] = "gzip"
    level: int = Field(default=6, ge=0, le=9)
    max_decompressed_size: int | None = Field(default=None, ge=0)


class LengthPrefixStepModel(_BaseStepModel):
    """Declarative step specification for `LengthPrefixTransform`."""

    type: Literal["length_prefix"] = "length_prefix"
    width: Literal[2, 4, 8] = 4
    endian: Literal["big", "little"] = "big"


class PrependAppendStepModel(_BaseStepModel):
    """Declarative step specification for `PrependAppendTransform`.

    `prefix_b64` and `suffix_b64` hold standard Base64-encoded bytes so arbitrary
    binary headers and trailers serialize cleanly in JSON.
    """

    type: Literal["prepend_append"] = "prepend_append"
    prefix_b64: str = ""
    suffix_b64: str = ""

    @field_validator("prefix_b64", "suffix_b64")
    @classmethod
    def _check_base64(cls, value: str) -> str:
        return _validate_base64_str(value=value)


class Pkcs7PaddingStepModel(_BaseStepModel):
    """Declarative step specification for `Pkcs7PaddingTransform`."""

    type: Literal["pkcs7_padding"] = "pkcs7_padding"
    block_size: int = Field(default=16, ge=1, le=255)


TransformStepSpecModel = Annotated[
    AesGcmStepModel
    | ChaCha20Poly1305StepModel
    | AesCbcHmacStepModel
    | XorStepModel
    | Base64StepModel
    | Base32StepModel
    | HexStepModel
    | ZlibStepModel
    | GzipStepModel
    | LengthPrefixStepModel
    | PrependAppendStepModel
    | Pkcs7PaddingStepModel,
    Field(discriminator="type"),
]


class TransformPipeline:
    """Ordered composition of reversible byte transforms.

    `pack()` applies each transform's `forward()` in order; `unpack()` applies each
    transform's `reverse()` in reverse order. Optional `aad` is passed to every
    `BaseAeadTransform` step in the pipeline and ignored by non-AEAD transforms.

    Args:
        transforms: Ordered sequence of transforms implementing `forward()` and
            `reverse()`.

    Raises:
        InvalidCryptoParameterError: If any element does not provide callable
            `forward` and `reverse` methods.
    """

    def __init__(self, transforms: Sequence[Transform]):
        validated: list[Transform] = []
        for transform in transforms:
            if not callable(getattr(transform, "forward", None)) or not callable(
                getattr(transform, "reverse", None)
            ):
                raise InvalidCryptoParameterError(
                    message=(
                        "Every pipeline element must provide callable 'forward' "
                        "and 'reverse' methods."
                    ),
                )
            validated.append(transform)
        self._transforms: tuple[Transform, ...] = tuple(validated)

    @property
    def transforms(self) -> tuple[Transform, ...]:
        """The ordered tuple of transforms in this pipeline."""
        return self._transforms

    def pack(self, data: bytes, aad: bytes = b"") -> bytes:
        """Applies all transforms forward in order.

        Args:
            data: Input bytes to transform.
            aad: Optional associated authenticated data forwarded to `BaseAeadTransform`
                steps.

        Returns:
            Transformed wire bytes.
        """
        current = data
        for transform in self._transforms:
            if isinstance(transform, BaseAeadTransform):
                current = transform.forward(data=current, aad=aad)
            else:
                current = transform.forward(current)
        return current

    def unpack(self, data: bytes, aad: bytes = b"") -> bytes:
        """Applies all transforms in reverse order.

        Args:
            data: Wire bytes produced by `pack()`.
            aad: Associated authenticated data matching the `pack()` call.

        Returns:
            Recovered original bytes.
        """
        current = data
        for transform in reversed(self._transforms):
            if isinstance(transform, BaseAeadTransform):
                current = transform.reverse(data=current, aad=aad)
            else:
                current = transform.reverse(current)
        return current

    def pack_text(
        self,
        text: str,
        aad: bytes = b"",
        encoding: str = "utf-8",
    ) -> bytes:
        """Encodes `text` using `encoding` and runs `pack()`.

        Raises:
            EncodingError: If `text` cannot be encoded with `encoding`.
        """
        try:
            encoded = text.encode(encoding)
        except (ValueError, LookupError) as exc:
            raise EncodingError(
                message=f"Failed to encode text with '{encoding}': {exc}",
            ) from None
        return self.pack(data=encoded, aad=aad)

    def unpack_text(
        self,
        data: bytes,
        aad: bytes = b"",
        encoding: str = "utf-8",
    ) -> str:
        """Runs `unpack()` and decodes the resulting bytes using `encoding`.

        Raises:
            EncodingError: If the unpacked bytes cannot be decoded with `encoding`.
        """
        raw = self.unpack(data=data, aad=aad)
        try:
            return raw.decode(encoding)
        except (ValueError, LookupError) as exc:
            raise EncodingError(
                message=f"Failed to decode text with '{encoding}': {exc}",
            ) from None

    def pack_json(self, value: Any, aad: bytes = b"") -> bytes:
        """Serializes `value` to UTF-8 JSON bytes and runs `pack()`.

        Raises:
            EncodingError: If `value` is not JSON-serializable.
        """
        try:
            serialized = to_json(value, inf_nan_mode="null")
        except PydanticSerializationError as exc:
            raise EncodingError(
                message=f"Failed to serialize value to JSON: {exc}",
            ) from None
        return self.pack(data=serialized, aad=aad)

    def unpack_json(self, data: bytes, aad: bytes = b"") -> Any:
        """Runs `unpack()` and deserializes the resulting UTF-8 JSON bytes.

        Raises:
            EncodingError: If the unpacked bytes are not valid JSON.
        """
        raw = self.unpack(data=data, aad=aad)
        try:
            return from_json(raw, allow_inf_nan=False)
        except ValueError as exc:
            raise EncodingError(
                message=f"Failed to parse JSON payload: {exc}",
            ) from None

    def compose(self, other: TransformPipeline) -> TransformPipeline:
        """Returns a new pipeline running `self` followed by `other`."""
        return TransformPipeline(transforms=self._transforms + other._transforms)


class PipelineSpecModel(BaseModel):
    """JSON-serializable specification of a `TransformPipeline`.

    Key-bearing steps reference keys by symbolic `key_ref` identifiers rather than
    embedding raw key bytes. Call `build_pipeline()` with a key resolver to
    instantiate a runnable `TransformPipeline`.
    """

    model_config = ConfigDict(extra="forbid")

    steps: list[TransformStepSpecModel]

    def referenced_key_refs(self) -> frozenset[str]:
        """Returns all unique key references required by the steps in this spec."""
        refs: set[str] = set()
        for step in self.steps:
            if isinstance(
                step,
                (AesGcmStepModel, ChaCha20Poly1305StepModel, XorStepModel),
            ):
                refs.add(step.key_ref)
            elif isinstance(step, AesCbcHmacStepModel):
                refs.add(step.encryption_key_ref)
                refs.add(step.mac_key_ref)
        return frozenset(refs)

    def build_pipeline(
        self,
        resolve_key: Callable[[str], bytes] | None = None,
    ) -> TransformPipeline:
        """Instantiates a `TransformPipeline` from this specification.

        Args:
            resolve_key: Callable mapping a symbolic `key_ref` string to raw key
                bytes. Required whenever the spec contains key-bearing steps.

        Returns:
            A configured `TransformPipeline`.

        Raises:
            PipelineSpecError: If a key-bearing step has no `resolve_key` callable or
                a referenced key cannot be resolved.
            InvalidCryptoParameterError: If a resolved key is invalid for its step.
        """

        def lookup_key(key_ref: str) -> bytes:
            if resolve_key is None:
                raise PipelineSpecError(
                    message=(
                        f"Pipeline step references key '{key_ref}', but no "
                        "'resolve_key' callback was provided."
                    ),
                )
            try:
                key_bytes = resolve_key(key_ref)
            except KeyError:
                raise PipelineSpecError(
                    message=f"Could not resolve key reference '{key_ref}'.",
                ) from None
            if not isinstance(key_bytes, bytes):
                raise PipelineSpecError(
                    message=(
                        f"Resolved key for reference '{key_ref}' must be bytes, "
                        f"got {type(key_bytes).__name__}."
                    ),
                )
            return key_bytes

        built: list[Transform] = []
        for step in self.steps:
            if isinstance(step, AesGcmStepModel):
                built.append(AesGcmTransform(key=lookup_key(key_ref=step.key_ref)))
            elif isinstance(step, ChaCha20Poly1305StepModel):
                built.append(
                    ChaCha20Poly1305Transform(key=lookup_key(key_ref=step.key_ref))
                )
            elif isinstance(step, AesCbcHmacStepModel):
                built.append(
                    AesCbcHmacTransform(
                        encryption_key=lookup_key(key_ref=step.encryption_key_ref),
                        mac_key=lookup_key(key_ref=step.mac_key_ref),
                    )
                )
            elif isinstance(step, XorStepModel):
                built.append(XorTransform(key=lookup_key(key_ref=step.key_ref)))
            elif isinstance(step, Base64StepModel):
                built.append(
                    Base64Transform(
                        url_safe=step.url_safe,
                        strip_padding=step.strip_padding,
                    )
                )
            elif isinstance(step, Base32StepModel):
                built.append(
                    Base32Transform(
                        strip_padding=step.strip_padding,
                        lowercase=step.lowercase,
                    )
                )
            elif isinstance(step, HexStepModel):
                built.append(HexTransform(uppercase=step.uppercase))
            elif isinstance(step, ZlibStepModel):
                built.append(
                    ZlibTransform(
                        level=step.level,
                        max_decompressed_size=step.max_decompressed_size,
                    )
                )
            elif isinstance(step, GzipStepModel):
                built.append(
                    GzipTransform(
                        level=step.level,
                        max_decompressed_size=step.max_decompressed_size,
                    )
                )
            elif isinstance(step, LengthPrefixStepModel):
                built.append(
                    LengthPrefixTransform(
                        width=step.width,
                        endian=step.endian,
                    )
                )
            elif isinstance(step, PrependAppendStepModel):
                prefix = (
                    base64.b64decode(step.prefix_b64.encode("ascii"))
                    if step.prefix_b64
                    else b""
                )
                suffix = (
                    base64.b64decode(step.suffix_b64.encode("ascii"))
                    if step.suffix_b64
                    else b""
                )
                built.append(PrependAppendTransform(prefix=prefix, suffix=suffix))
            elif isinstance(step, Pkcs7PaddingStepModel):
                built.append(Pkcs7PaddingTransform(block_size=step.block_size))

        return TransformPipeline(transforms=built)
