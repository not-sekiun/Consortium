import uuid
from abc import abstractmethod
from collections.abc import Collection, Sequence
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from consortium.api.models.user_models import UserSort
    from consortium.framework.objects.role_objects import RoleReference
    from consortium.framework.objects.user_account_objects import UserAccount
    from consortium.framework.objects.user_objects import UserProtocol


class UsersServiceProtocol(Protocol):
    """Manages the users who are logged in."""

    @abstractmethod
    def has_active_session(self, user_id: str | uuid.UUID) -> bool:
        """Returns whether an active session exists for the given user ID."""

    @abstractmethod
    def get(self, user_id: str | uuid.UUID) -> UserProtocol:
        """Returns a currently logged-in user by their user ID.

        Args:
            user_id: The ID of the user to retrieve.

        Returns:
            The user with the specified ID.

        Raises:
            UserIDNotFoundError: If no logged-in user with the given ID exists.
        """

    @abstractmethod
    def get_by_access_token(self, access_token: str) -> UserProtocol:
        """Returns a currently logged-in user by their access token.

        Args:
            access_token: The JWT subject string used as the access token.

        Returns:
            The user whose access token matches.

        Raises:
            UserAccessTokenNotFoundError: If no logged-in user has the given access
                token.
        """

    @abstractmethod
    def get_all(
        self,
        user_account_id: str | uuid.UUID | None = None,
        ids: Collection[str | uuid.UUID] | None = None,
        id_prefix: str | None = None,
        search: str | None = None,
        sort: UserSort = "datetime_connected",
        limit: int | None = None,
        offset: int | None = None,
    ) -> Sequence[UserProtocol]:
        """Returns the logged-in users that match every filter, sorted and then paged.

        Without arguments, every active user session is returned, the earliest connected
        first.

        Args:
            user_account_id: Only sessions of this user account. A value that is not a
                valid UUID matches no sessions.
            ids: Only sessions with these IDs. An empty collection matches no sessions.
                IDs that no session has, and values that are not valid UUIDs, are left
                out.
            id_prefix: Only sessions whose ID starts with this. Case and hyphens do not
                matter. A prefix that no UUID can have matches no sessions.
            search: Only sessions whose username or display name contains this text,
                ignoring case. No character is a wildcard.
            sort: The field to sort by, or `-field` for descending. `username` ignores
                case. Sessions with the same value are ordered by ID.
            limit: The most sessions to return. When `None`, all matching sessions are
                returned.
            offset: How many matching sessions to skip, in the order of `sort`. Sessions
                started, ended or renamed between two calls can shift a page.

        Returns:
            The matching user sessions. Empty if none match.

        Raises:
            InvalidPageError: If `limit` is below 1 or `offset` is below 0.
        """

    @abstractmethod
    def get_all_by_user_account_id(
        self,
        user_account_id: str | uuid.UUID,
    ) -> Sequence[UserProtocol]:
        """Returns all currently logged-in users belonging to a user account.

        Args:
            user_account_id: The ID of the user account whose sessions to retrieve.

        Returns:
            A list of active user sessions belonging to the account.
        """

    @abstractmethod
    def update(
        self,
        user_id: str | uuid.UUID,
        display_name: str,
    ) -> UserProtocol:
        """Updates the display name of a logged-in user.

        Emits a `USER_UPDATED` event if the display name changed.

        Args:
            user_id: The ID of the user to update.
            display_name: The new display name to set.

        Returns:
            The updated user.

        Raises:
            UserIDNotFoundError: If no logged-in user with the given ID exists.
        """

    @abstractmethod
    def create(
        self,
        username: str | None = None,
        role: RoleReference | None = None,
        user_account: UserAccount | None = None,
        display_name: str | None = None,
    ) -> UserProtocol:
        """Creates an active user session and registers it in the active users registry.

        Account-backed sessions must pass `user_account` (and omit `username` and
        `role`), whereas accountless sessions must pass `username` and `role` (and
        omit `user_account`). Emits a `USER_LOGGED_IN` event after creating the session.

        The session ends by itself when its access token expires, as if deleted with
        `delete`.

        Args:
            username: The username for an accountless session. Must be non-empty.
            role: The role assigned to an accountless session. A role that does not
                exist grants no permissions.
            user_account: Optional backing user account for an account-backed session.
            display_name: Optional display name for the session. When `None`, it is
                `username`, or the username of `user_account`.

        Returns:
            The newly created user session.

        Raises:
            ValueError: If both `user_account` and `username`/`role` are provided, or
                if `user_account` is `None` without both `username` and `role`.
            EmptyUserUsernameError: If the effective username is empty.
        """

    @abstractmethod
    def delete(self, user_id: str | uuid.UUID) -> None:
        """Ends a user session and removes it from the active users registry.

        Emits a `USER_LOGGED_OUT` event after removing the session.

        Args:
            user_id: The ID of the user session to end.

        Raises:
            UserIDNotFoundError: If no logged-in user with the given ID exists.
        """

    @abstractmethod
    def delete_all_by_user_account_id(
        self,
        user_account_id: str | uuid.UUID,
    ) -> Sequence[UserProtocol]:
        """Revokes all active sessions belonging to a user account.

        Emits a `USER_LOGGED_OUT` event for each session.

        Args:
            user_account_id: The ID of the user account whose sessions to revoke.

        Returns:
            The list of revoked user sessions.
        """
