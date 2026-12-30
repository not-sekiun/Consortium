from typing import Literal

EncryptionKeySort = Literal["datetime_created", "-datetime_created", "name", "-name"]
"""The order of a list of encryption keys: a field, or `-field` for descending."""

EncryptionProfileSort = Literal[
    "datetime_created", "-datetime_created", "name", "-name"
]
"""The order of a list of encryption profiles: a field, or `-field` for descending."""
