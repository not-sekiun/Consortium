import asyncio
import datetime
import uuid
from collections.abc import Collection
from functools import partial

from loguru import logger

from consortium.api.models.enums import EventType
from consortium.api.models.user_models import UserSort
from consortium.framework._core.logger_type import LoggerType
from consortium.framework._core.utils import utc_now
from consortium.framework.objects.role_objects import RoleReference
from consortium.framework.objects.user_account_objects import UserAccount
from consortium.framework.service_exceptions.users_service_exceptions import (
    EmptyUserUsernameError,
    UserAccessTokenNotFoundError,
    UserIDNotFoundError,
)
from consortium.framework.services.users_service import (
    UsersServiceProtocol,
)
from consortium.server.objects.user_objects import User
from consortium.server.services.events_service import EventsService
from consortium.server.services.logging_service import LoggingService
from consortium.server.utils.background_task_utils import run_async_background_task
from consortium.server.utils.collection_utils import filter_sort_and_page_items
from consortium.server.utils.error_utils import (
    log_and_propagate_error_on_service_method,
)
from consortium.server.utils.uuid_utils import normalize_uuid, parse_uuid


class UsersService(UsersServiceProtocol):
    def __init__(
        self,
        events_service: EventsService,
        logging_service: LoggingService,
        session_lifetime: datetime.timedelta,
    ) -> None:
        self._events_service = events_service
        self._logging_service = logging_service
        self._session_lifetime = session_lifetime
        self._users = {}
        # Maps each active user ID to the timer that ends its session.
        self._expiry_timers: dict[str, asyncio.TimerHandle] = {}
        self._logger = logger.bind(
            logger_name=str(self), logger_type=LoggerType.SERVICE_LOGGER
        )
        self._logger.debug("Started {}", self)

    def __str__(self) -> str:
        return "Users Service"

    def __repr__(self) -> str:
        return "UsersService()"

    def has_active_session(self, user_id: str | uuid.UUID) -> bool:
        return normalize_uuid(value=user_id) in self._users

    @log_and_propagate_error_on_service_method
    def get(self, user_id: str | uuid.UUID) -> User:
        user_id = normalize_uuid(user_id)

        try:
            user = self._users[user_id]
        except KeyError:
            raise UserIDNotFoundError(user_id=user_id) from None

        self._logger.debug("Retrieved user by user ID '{}': {!r}", user_id, user)
        return user

    @log_and_propagate_error_on_service_method
    def get_by_access_token(self, access_token: str) -> User:
        for user in self.get_all():
            if str(user.json_web_token.subject) == access_token:
                self._logger.debug(
                    "Retrieved user by access value '{}': {!r}",
                    self._logging_service.secret(value=access_token),
                    user,
                )
                return user
        raise UserAccessTokenNotFoundError(access_token=access_token)

    @log_and_propagate_error_on_service_method
    def get_all(
        self,
        user_account_id: str | uuid.UUID | None = None,
        ids: Collection[str | uuid.UUID] | None = None,
        id_prefix: str | None = None,
        search: str | None = None,
        sort: UserSort = "datetime_connected",
        limit: int | None = None,
        offset: int | None = None,
    ) -> list[User]:
        users = list(self._users.values())
        if user_account_id is not None:
            # A value that is not a UUID matches nothing, not even a session without an
            # account.
            wanted_id = parse_uuid(value=user_account_id)
            users = [
                user
                for user in users
                if wanted_id is not None and user.user_account_id == wanted_id
            ]
        users = filter_sort_and_page_items(
            items=users,
            get_id=lambda user: user.user_id,
            get_search_texts=lambda user: (user.username, user.display_name),
            sort_keys={
                "datetime_connected": lambda user: user.datetime_connected,
                "username": lambda user: user.username,
            },
            ids=ids,
            id_prefix=id_prefix,
            search=search,
            sort=sort,
            limit=limit,
            offset=offset,
        )
        self._logger.debug("Retrieved users ({} retrieved)", len(users))
        return users

    @log_and_propagate_error_on_service_method
    def get_all_by_user_account_id(
        self,
        user_account_id: str | uuid.UUID,
    ) -> list[User]:
        normalized_account_id = normalize_uuid(value=user_account_id)
        matching_users = [
            user
            for user in self.get_all()
            if (
                user.user_account_id is not None
                and str(user.user_account_id) == normalized_account_id
            )
        ]
        self._logger.debug(
            "Retrieved users for user account ID '{}' ({} user(s) retrieved)",
            normalized_account_id,
            len(matching_users),
        )
        return matching_users

    @log_and_propagate_error_on_service_method
    def update(
        self,
        user_id: str | uuid.UUID,
        display_name: str,
    ) -> User:
        user = self.get(user_id=user_id)

        old_display_name = user.display_name
        user.display_name = display_name
        self._logger.info(
            "Updated user display name for {}: '{}' -> '{}'",
            user,
            old_display_name,
            display_name,
        )
        if display_name != old_display_name:
            self.publish_updated(users=[user])
        return user

    # Also called by the services that change a session's username, role or permissions.
    # Everyone with an events connection may receive this about their own session, so it
    # holds nothing that needs a permission to read.
    def publish_updated(self, users: list[User]) -> None:
        for user in users:
            run_async_background_task(
                coroutine=self._events_service.trigger(
                    event_type=EventType.USER_UPDATED,
                    message=f"User updated: {user}",
                    data={"user_id": str(user.user_id)},
                )
            )

    @log_and_propagate_error_on_service_method
    def create(
        self,
        username: str | None = None,
        role: RoleReference | None = None,
        user_account: UserAccount | None = None,
        display_name: str | None = None,
    ) -> User:
        if user_account is not None:
            if username is not None or role is not None:
                raise ValueError(
                    "Cannot specify `username` or `role` when `user_account` is provided.",
                )
            if not user_account.username:
                raise EmptyUserUsernameError()
            user = User(
                session_lifetime=self._session_lifetime,
                user_account=user_account,
                display_name=display_name,
            )
        else:
            if username is None or role is None:
                raise ValueError(
                    "`username` and `role` are required when user_account is None.",
                )
            if not username:
                raise EmptyUserUsernameError()
            user = User(
                session_lifetime=self._session_lifetime,
                username=username,
                role=role,
                display_name=display_name,
            )

        self._users[str(user.user_id)] = user
        # HTTP requests check the token's own expiry, but websockets only check that the
        # session exists, so it has to be removed for them to end with it.
        self._expiry_timers[str(user.user_id)] = asyncio.get_running_loop().call_later(
            (user.json_web_token.expires - utc_now()).total_seconds(),
            partial(self.delete, user_id=user.user_id),
        )

        run_async_background_task(
            coroutine=self._events_service.trigger(
                event_type=EventType.USER_LOGGED_IN,
                message=f"User logged in: {user}",
                data=user.to_json(),
            )
        )
        self._logger.info("User logged in: {}", user)
        self._logger.debug("- {!r}", user)

        return user

    @log_and_propagate_error_on_service_method
    def delete(self, user_id: str | uuid.UUID) -> None:
        user = self.get(user_id=user_id)

        deleted_user = self._users.pop(str(user.user_id))
        self._expiry_timers.pop(str(user.user_id)).cancel()

        run_async_background_task(
            coroutine=self._events_service.trigger(
                event_type=EventType.USER_LOGGED_OUT,
                message=f"User logged out: {deleted_user}",
                data={"user_id": str(user.user_id)},
            )
        )
        self._logger.info("User logged out: {}", deleted_user)
        self._logger.debug("- {!r}", deleted_user)

    @log_and_propagate_error_on_service_method
    def delete_all_by_user_account_id(
        self,
        user_account_id: str | uuid.UUID,
    ) -> list[User]:
        revoked_users = self.get_all_by_user_account_id(
            user_account_id=user_account_id,
        )
        for user in revoked_users:
            self.delete(user_id=user.user_id)
        return revoked_users
