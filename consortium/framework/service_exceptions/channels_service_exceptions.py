"""
Exception hierarchy:

- [`BaseServiceError`][consortium.framework.service_exceptions.base_service_exception.BaseServiceError]
    - [`ChannelsServiceError`][consortium.framework.service_exceptions.channels_service_exceptions.ChannelsServiceError]
        - [`ChannelNotFoundError`][consortium.framework.service_exceptions.channels_service_exceptions.ChannelNotFoundError]
        - [`ChannelAlreadyAttachedError`][consortium.framework.service_exceptions.channels_service_exceptions.ChannelAlreadyAttachedError]
"""

import uuid

from consortium.framework.service_exceptions.base_service_exception import (
    BaseServiceError,
)


class ChannelsServiceError(BaseServiceError):
    """Base exception for all errors that occur within the channels service."""

    code = "CHANNELS_SERVICE_ERROR"


class ChannelNotFoundError(ChannelsServiceError):
    """Raised when no open channel is registered under the requested channel ID."""

    code = "CHANNEL_NOT_FOUND_ERROR"

    def __init__(self, channel_id: str | uuid.UUID) -> None:
        super().__init__(
            message=(
                "Failed to find the requested channel. No open channel was found with "
                f"the provided channel ID '{channel_id}'."
            ),
        )


class ChannelAlreadyAttachedError(ChannelsServiceError):
    """Raised when attaching to a channel that already has a peer attached."""

    code = "CHANNEL_ALREADY_ATTACHED_ERROR"

    def __init__(self, channel_id: str | uuid.UUID) -> None:
        super().__init__(
            message=(
                f"Failed to attach to channel '{channel_id}'. Another peer is already "
                "attached to it."
            ),
        )
