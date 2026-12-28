import uuid
from abc import abstractmethod
from datetime import datetime
from typing import Any, Protocol

from consortium.framework.objects.role_objects import RoleReference
from consortium.framework.objects.user_account_objects import UserAccount


class UserProtocol(Protocol):
    """A user who is logged in to the server. Each login is a user of its own.

    Attributes:
        user_id: The unique ID of the user.
        user_account: The account the user logged in with, or `None` if the user was
            created without one.
        display_name: The name shown to other users.
        datetime_connected: When the user logged in, in UTC.
        datetime_last_active: When the user last made a request, in UTC.
    """

    user_id: uuid.UUID
    user_account: UserAccount | None
    display_name: str
    datetime_connected: datetime
    datetime_last_active: datetime

    @property
    @abstractmethod
    def username(self) -> str:
        """The username of the user."""

    @property
    @abstractmethod
    def role(self) -> RoleReference:
        """The role of the user."""

    @property
    @abstractmethod
    def user_account_id(self) -> uuid.UUID | None:
        """The ID of the account, or `None` if the user has none."""

    @abstractmethod
    def to_json(self) -> dict[str, Any]:
        """Serializes the user to a JSON-compatible dictionary."""
