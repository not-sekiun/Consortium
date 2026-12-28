from pydantic import JsonValue

from consortium.framework.framework_exceptions.base_framework_exception import (
    BaseFrameworkError,
)


class CryptoFrameworkError(BaseFrameworkError):
    """Base exception for all errors raised by the crypto framework primitives."""

    code = "CRYPTO_FRAMEWORK_ERROR"


class InvalidCryptoParameterError(CryptoFrameworkError):
    """Raised when a cryptographic primitive or transform receives an invalid configuration parameter."""

    code = "INVALID_CRYPTO_PARAMETER_ERROR"

    def __init__(self, message: str):
        super().__init__(message=message)


class PipelineSpecError(CryptoFrameworkError):
    """Raised when a declarative pipeline specification is invalid or cannot be built."""

    code = "PIPELINE_SPEC_ERROR"

    def __init__(self, message: str):
        super().__init__(message=message)


class CryptoOperationError(CryptoFrameworkError):
    """Base exception for runtime failures during cryptographic, encoding, compression, or framing operations."""

    code = "CRYPTO_OPERATION_ERROR"


class DecryptionError(CryptoOperationError):
    """Raised when ciphertext decryption or authentication fails."""

    code = "DECRYPTION_ERROR"

    def __init__(self, message: str = "Decryption or authentication failed."):
        super().__init__(message=message)


class EncodingError(CryptoOperationError):
    """Raised when encoding or decoding data fails."""

    code = "ENCODING_ERROR"

    def __init__(self, message: str):
        super().__init__(message=message)


class CompressionError(CryptoOperationError):
    """Raised when compressing or decompressing data fails."""

    code = "COMPRESSION_ERROR"

    def __init__(self, message: str, detail: dict[str, JsonValue] | None = None):
        super().__init__(message=message, detail=detail)


class DecompressionLimitExceededError(CompressionError):
    """Raised when decompressed data exceeds the configured maximum output size."""

    code = "DECOMPRESSION_LIMIT_EXCEEDED_ERROR"

    def __init__(self, max_decompressed_size: int):
        super().__init__(
            message=(
                "Decompressed output exceeded the configured maximum size of "
                f"{max_decompressed_size} bytes."
            ),
            detail={"max_decompressed_size": max_decompressed_size},
        )


class FramingError(CryptoOperationError):
    """Raised when packing or unpacking framed data fails."""

    code = "FRAMING_ERROR"

    def __init__(self, message: str):
        super().__init__(message=message)


class SignatureVerificationError(CryptoOperationError):
    """Raised when verifying a digital signature fails."""

    code = "SIGNATURE_VERIFICATION_ERROR"

    def __init__(self, message: str = "Signature verification failed."):
        super().__init__(message=message)
