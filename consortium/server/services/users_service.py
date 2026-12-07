import uuid

from loguru import logger

from consortium.framework.event_hooks.event_type import EventType
from consortium.server.exceptions.service_exceptions.users_service_exceptions import (
    EmptyUserUsernameError,
    InvalidUserRoleError,
    UserAccessTokenNotFoundError,
    UserIDNotFoundError,
)
from consortium.server.models.logging_models import LoggerType
from consortium.server.models.user_account_models import UserAccountModel
from consortium.server.objects.user_objects import User
from consortium.server.services.authorization_service import AuthorizationService
from consortium.server.services.events_service import EventsService
from consortium.server.services.logging_service import LoggingService
from consortium.server.utils import (
    log_and_propagate_error_on_service_method,
    normalize_uuid,
    run_async_background_task,
)


class UsersService:
    def __init__(
        self,
        events_service: EventsService,
        authorization_service: AuthorizationService,
        logging_service: LoggingService,
    ) -> None:
        self._events_service = events_service
        self._authorization_service = authorization_service
        self._logging_service = logging_service
        self._users = {}
        self._logger = logger.bind(
            logger_name=str(self), logger_type=LoggerType.SERVICE_LOGGER
        )
        self._logger.debug("Started {}", self)

    def __str__(self) -> str:
        return "Users Service"

    def __repr__(self) -> str:
        return "UsersService()"

    def has_active_session(self, user_id: str | uuid.UUID) -> bool:
        """Returns whether an active session exists for the given user ID."""
        return normalize_uuid(value=user_id) in self._users

    @log_and_propagate_error_on_service_method
    def get_user_by_user_id(self, user_id: str | uuid.UUID) -> User:
        """Returns a currently logged-in user by their user ID.

        Args:
            user_id: The ID of the user to retrieve.

        Returns:
            The user with the specified ID.

        Raises:
            UserIDNotFoundError: If no logged-in user with the given ID exists.
        """
        user_id = normalize_uuid(user_id)

        try:
            user = self._users[user_id]
        except KeyError:
            raise UserIDNotFoundError(user_id=user_id) from None

        self._logger.debug("Retrieved user by user ID '{}': {!r}", user_id, user)
        return user

    @log_and_propagate_error_on_service_method
    def get_user_by_access_token(self, access_token: str) -> User:
        """Returns a currently logged-in user by their access token.

        Args:
            access_token: The JWT subject string used as the access token.

        Returns:
            The user whose access token matches.

        Raises:
            UserAccessTokenNotFoundError: If no logged-in user has the given access
                token.
        """
        for user in self.get_all_users():
            if str(user.json_web_token.subject) == access_token:
                self._logger.debug(
                    "Retrieved user by access value '{}': {!r}",
                    self._logging_service.secret(value=access_token),
                    user,
                )
                return user
        raise UserAccessTokenNotFoundError(access_token=access_token)

    @log_and_propagate_error_on_service_method
    def get_all_users(self) -> list[User]:
        """Returns all currently logged-in users.

        Returns:
            A list of all active user sessions. Empty if no users are logged in.
        """
        all_users = list(self._users.values())
        self._logger.debug(
            "Retrieved all users ({} user(s) retrieved)",
            len(all_users),
        )
        return all_users

    @log_and_propagate_error_on_service_method
    def get_users_by_user_account_id(
        self,
        user_account_id: str | uuid.UUID,
    ) -> list[User]:
        """Returns all currently logged-in users belonging to a user account.

        Args:
            user_account_id: The ID of the user account whose sessions to retrieve.

        Returns:
            A list of active user sessions belonging to the account.
        """
        normalized_account_id = normalize_uuid(value=user_account_id)
        matching_users = [
            user
            for user in self.get_all_users()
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
    def update_user_display_name_by_user_id(
        self,
        display_name: str,
        user_id: str | uuid.UUID,
    ) -> User:
        """Updates the display name of a logged-in user.

        Args:
            display_name: The new display name to set.
            user_id: The ID of the user to update.

        Returns:
            The updated user.

        Raises:
            UserIDNotFoundError: If no logged-in user with the given ID exists.
        """
        user = self.get_user_by_user_id(user_id=user_id)

        old_display_name = user.display_name
        user.display_name = display_name
        self._logger.info(
            "Updated user display name for {}: '{}' -> '{}'",
            user,
            old_display_name,
            display_name,
        )
        return user

    @log_and_propagate_error_on_service_method
    def create_user(
        self,
        username: str | None = None,
        role: str | None = None,
        user_account: UserAccountModel | None = None,
        display_name: str | None = None,
    ) -> User:
        """Creates an active user session and registers it in the active users registry.

        Account-backed sessions must pass `user_account` (and omit `username` and
        `role`), whereas accountless sessions must pass `username` and `role` (and
        omit `user_account`). Emits a `USER_LOGGED_IN` event after creating the session.

        Args:
            username: The username for an accountless session. Must be non-empty.
            role: The role assigned to an accountless session. Must be a registered
                role.
            user_account: Optional backing user account for an account-backed session.
            display_name: Optional display name for the session. Defaults to
                `username` when `None`.

        Returns:
            The newly created user session.

        Raises:
            ValueError: If both `user_account` and `username`/`role` are provided, or
                if `user_account` is `None` without both `username` and `role`.
            EmptyUserUsernameError: If the effective username is empty.
            InvalidUserRoleError: If the effective role is not a registered role.
        """
        if user_account is not None:
            if username is not None or role is not None:
                raise ValueError(
                    "Cannot specify `username` or `role` when `user_account` is provided.",
                )
            if not user_account.username:
                raise EmptyUserUsernameError()
            if user_account.role not in self._authorization_service.get_all_roles():
                raise InvalidUserRoleError(role=user_account.role)
            user = User(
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
            if role not in self._authorization_service.get_all_roles():
                raise InvalidUserRoleError(role=role)
            user = User(
                username=username,
                role=role,
                display_name=display_name,
            )

        self._users[str(user.user_id)] = user

        run_async_background_task(
            coroutine=self._events_service.trigger_event(
                event_type=EventType.USER_LOGGED_IN,
                message=f"User logged in: {user}",
                data=user.to_json(),
            )
        )
        self._logger.info("User logged in: {}", user)
        self._logger.debug("- {!r}", user)

        return user

    @log_and_propagate_error_on_service_method
    def delete_user_by_user_id(self, user_id: str | uuid.UUID) -> None:
        """Ends a user session and removes it from the active users registry.

        Emits a `USER_LOGGED_OUT` event after removing the session.

        Args:
            user_id: The ID of the user session to end.

        Raises:
            UserIDNotFoundError: If no logged-in user with the given ID exists.
        """
        user = self.get_user_by_user_id(user_id=user_id)

        deleted_user = self._users.pop(str(user.user_id))

        run_async_background_task(
            coroutine=self._events_service.trigger_event(
                event_type=EventType.USER_LOGGED_OUT,
                message=f"User logged out: {deleted_user}",
                data={"user_id": str(user.user_id)},
            )
        )
        self._logger.info("User logged out: {}", deleted_user)
        self._logger.debug("- {!r}", deleted_user)

    @log_and_propagate_error_on_service_method
    def delete_users_by_user_account_id(
        self,
        user_account_id: str | uuid.UUID,
    ) -> list[User]:
        """Revokes all active sessions belonging to a user account.

        Args:
            user_account_id: The ID of the user account whose sessions to revoke.

        Returns:
            The list of revoked user sessions.
        """
        revoked_users = self.get_users_by_user_account_id(
            user_account_id=user_account_id,
        )
        for user in revoked_users:
            self.delete_user_by_user_id(user_id=user.user_id)
        return revoked_users
