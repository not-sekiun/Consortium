import uuid

from consortium.framework._core.utils import utc_now


# The connection of a remote provider, from its hello until it disconnects.
class RemoteProviderSession:
    def __init__(self, provider_name: str, protocol_version: str, remote_address: str):
        self.session_id = uuid.uuid4()
        self.provider_name = provider_name
        self.protocol_version = protocol_version
        self.remote_address = remote_address
        self.datetime_connected = utc_now()
        self.datetime_last_seen = self.datetime_connected

    def __str__(self) -> str:
        return f"'{self.provider_name}' ({self.session_id})"

    def __repr__(self) -> str:
        return (
            f"RemoteProviderSession("
            f"session_id={self.session_id!r}, "
            f"provider_name={self.provider_name!r}, "
            f"protocol_version={self.protocol_version!r}, "
            f"remote_address={self.remote_address!r}, "
            f"datetime_connected={self.datetime_connected!r}, "
            f"datetime_last_seen={self.datetime_last_seen!r}"
            f")"
        )

    def record_contact(self) -> None:
        self.datetime_last_seen = utc_now()
