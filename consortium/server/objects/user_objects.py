import datetime
import uuid

import jwt

from consortium.framework._core.utils import utc_now
from consortium.framework.objects.role_objects import RoleReference
from consortium.framework.objects.user_account_objects import UserAccount
from consortium.framework.objects.user_objects import UserProtocol
from consortium.server.server_jwt_config import (
    JSON_WEB_TOKEN_ALGORITHMS,
    JSON_WEB_TOKEN_SECRET_KEY,
)


class JSONWebToken:
    def __init__(self, lifetime: datetime.timedelta):
        self.subject = uuid.uuid4()
        self.issued_at = utc_now()
        self.expires = self.issued_at + lifetime
        self.access_token = jwt.encode(
            {
                "sub": str(self.subject),
                "iat": int(self.issued_at.timestamp()),
                "exp": int(self.expires.timestamp()),
            },
            JSON_WEB_TOKEN_SECRET_KEY,
            algorithm=JSON_WEB_TOKEN_ALGORITHMS[0],
        )

    def to_json(self):
        return {
            "access_token": self.access_token,
            "token_type": "bearer",
        }


class User(UserProtocol):
    def __init__(
        self,
        session_lifetime: datetime.timedelta,
        username: str | None = None,
        role: RoleReference | None = None,
        user_account: UserAccount | None = None,
        display_name: str | None = None,
    ) -> None:
        if user_account is not None:
            if username is not None or role is not None:
                raise ValueError(
                    "Cannot specify username or role when user_account is provided.",
                )
            self.user_account: UserAccount | None = user_account
            self._username: str | None = None
            self._role: RoleReference | None = None
        else:
            if username is None or role is None:
                raise ValueError(
                    "username and role are required when user_account is None.",
                )
            self.user_account = None
            self._username = username
            self._role = role

        self.user_id = uuid.uuid4()
        self.display_name = display_name if display_name is not None else self.username
        self.datetime_connected = utc_now()
        self.datetime_last_active = self.datetime_connected
        self.json_web_token = JSONWebToken(lifetime=session_lifetime)

    @property
    def username(self) -> str:
        if self.user_account is not None:
            return self.user_account.username
        assert self._username is not None
        return self._username

    @property
    def role(self) -> RoleReference:
        if self.user_account is not None:
            return self.user_account.role
        assert self._role is not None
        return self._role

    @property
    def user_account_id(self) -> uuid.UUID | None:
        if self.user_account is not None:
            return self.user_account.user_account_id
        return None

    def to_json(self):
        return {
            "user_id": str(self.user_id),
            "username": self.username,
            "display_name": self.display_name,
            "role": self.role.to_json(),
            "user_account": (
                {
                    "user_account_id": str(self.user_account.user_account_id),
                    "username": self.user_account.username,
                }
                if self.user_account is not None
                else None
            ),
            "datetime_connected": self.datetime_connected.isoformat(),
            "datetime_last_active": self.datetime_last_active.isoformat(),
        }

    def __str__(self) -> str:
        return f"'{self.username}' ({self.user_id})"

    def __repr__(self) -> str:
        return (
            f"User("
            f"username={self.username!r}, "
            f"role={self.role!r}, "
            f"user_account={self.user_account!r}, "
            f"display_name={self.display_name!r}"
            f")"
        )
