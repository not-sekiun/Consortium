import uuid
from abc import abstractmethod
from collections.abc import Collection
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from consortium.api.models.user_account_models import UserAccountSort
    from consortium.framework.objects.user_account_objects import UserAccount


class UserAccountsServiceProtocol(Protocol):
    """Manages the accounts that users log in with."""

    @abstractmethod
    async def get(
        self,
        user_account_id: str | uuid.UUID,
    ) -> UserAccount:
        """Returns a user account by its ID.

        Args:
            user_account_id: The ID of the user account to retrieve.

        Returns:
            The requested user account.

        Raises:
            UserAccountIDNotFoundError: If no user account with the given ID exists.
            UserAccountsDatabaseError: If retrieving the account from the database
                fails.
        """

    @abstractmethod
    async def get_by_username(self, username: str) -> UserAccount:
        """Returns a user account by its username.

        Args:
            username: The username of the account to retrieve.

        Returns:
            The requested user account.

        Raises:
            UserAccountUsernameNotFoundError: If no user account with the given username
                exists.
            UserAccountsDatabaseError: If retrieving the account from the database
                fails.
        """

    @abstractmethod
    async def get_all(
        self,
        role_id: str | uuid.UUID | None = None,
        ids: Collection[str | uuid.UUID] | None = None,
        id_prefix: str | None = None,
        search: str | None = None,
        sort: UserAccountSort = "username",
        limit: int | None = None,
        offset: int | None = None,
    ) -> list[UserAccount]:
        """Returns the user accounts that match every filter, sorted and then paged.

        Without arguments, every user account is returned, sorted by username.

        Args:
            role_id: Only accounts with this role. A value that is not a valid UUID
                matches no accounts.
            ids: Only accounts with these IDs. An empty collection matches no accounts.
                IDs that no account has, and values that are not valid UUIDs, are left
                out.
            id_prefix: Only accounts whose ID starts with this. Case and hyphens do not
                matter. A prefix that no UUID can have matches no accounts.
            search: Only accounts whose username contains this text, ignoring case. No
                character is a wildcard.
            sort: The field to sort by, or `-field` for descending. Usernames are sorted
                ignoring case, and equal ones by ID.
            limit: The most accounts to return. When `None`, all matching accounts are
                returned.
            offset: How many matching accounts to skip, in the order of `sort`.
                Accounts created, renamed or deleted between two calls can shift a page.

        Returns:
            The matching user accounts. Empty if none match.

        Raises:
            InvalidPageError: If `limit` is below 1 or `offset` is below 0.
            UserAccountsDatabaseError: If retrieving accounts from the database fails.
        """

    @abstractmethod
    async def create(
        self,
        username: str,
        password: str,
        role_id: str | uuid.UUID,
    ) -> UserAccount:
        """Creates a new user account and persists it in the database.

        Args:
            username: The username for the new account. Must be unique and contain only
                printable ASCII characters, without a space at either end.
            password: The plaintext password for the new account. Must be non-empty and
                at most `MAX_PASSWORD_LENGTH` characters. Only its Argon2id hash is
                stored.
            role_id: The ID of the role to assign to the new account.

        Returns:
            The newly created user account.

        Raises:
            InvalidUserAccountUsernameError: If `username` is empty, starts or ends with
                a space, or contains anything but printable ASCII characters.
            EmptyUserAccountPasswordError: If `password` is empty.
            UserAccountPasswordTooLongError: If `password` is longer than
                `MAX_PASSWORD_LENGTH`.
            InvalidUserAccountRoleError: If no role has the ID `role_id`.
            UserAccountUsernameAlreadyExistsError: If an account with the given username
                already exists.
            UserAccountsDatabaseError: If creating the account in the database fails.
        """

    @abstractmethod
    async def update(
        self,
        user_account_id: str | uuid.UUID,
        username: str | None = None,
        password: str | None = None,
        role_id: str | uuid.UUID | None = None,
        current_password: str | None = None,
    ) -> UserAccount:
        """Updates a user account's username, password, and/or role.

        Only fields that are not `None` are updated. A field submitted with the value
        the account already holds is a no op: it is validated, then left unchanged and
        unlogged. Submitting an account's own username is therefore accepted rather than
        reported as a conflict.

        The update is atomic: either every supplied field is applied or, when an
        exception is raised, none is.

        Passwords are plaintext inputs; the account stores only an Argon2id hash. A
        password counts as changed only when it does not verify against the stored hash,
        so resubmitting the current password is a no op that writes nothing.

        When `current_password` is given, it must match the account's password at the
        moment the update is applied, so a concurrent password change cannot be
        overwritten by a request that only knew the earlier password.

        Active sessions of the account get the new username and role at once, but are
        not revoked. To revoke them, call
        `users.delete_all_by_user_account_id`.

        Emits a `USER_UPDATED` event for each of those sessions if the username or role
        changed.

        Args:
            user_account_id: The ID of the user account to update.
            username: The new username. When `None`, the username is not changed.
            password: The new plaintext password. When `None`, the password is not
                changed.
            role_id: The ID of the new role. When `None`, the role is not changed.
            current_password: The password the caller claims the account currently
                has. When `None`, no password check is made.

        Returns:
            The updated user account, whether or not any field changed.

        Raises:
            UserAccountAuthenticationError: If `current_password` is given and does not
                match the account's password. Nothing is changed.
            UserAccountIDNotFoundError: If no user account with the given ID exists.
            InvalidUserAccountUsernameError: If `username` is empty, starts or ends with
                a space, or contains anything but printable ASCII characters.
            EmptyUserAccountPasswordError: If `password` is an empty string.
            UserAccountPasswordTooLongError: If `password` is longer than
                `MAX_PASSWORD_LENGTH`.
            InvalidUserAccountRoleError: If no role has the ID `role_id`.
            UserAccountUsernameAlreadyExistsError: If a different account already has
                the given username.
            UserAccountsDatabaseError: If retrieving or updating the account in the
                database fails.
        """

    @abstractmethod
    async def delete(
        self,
        user_account_id: str | uuid.UUID,
    ) -> None:
        """Deletes a user account from the database.

        All active sessions for the account are revoked.

        Args:
            user_account_id: The ID of the user account to delete.

        Raises:
            UserAccountIDNotFoundError: If no user account with the given ID exists.
            UserAccountsDatabaseError: If retrieving or deleting the account in the
                database fails.
        """

    @abstractmethod
    async def authenticate(
        self,
        username: str,
        password: str,
    ) -> UserAccount:
        """Validates a username and password against registered user accounts.

        Args:
            username: The username to authenticate.
            password: The plaintext password to validate.

        Returns:
            The authenticated user account.

        Raises:
            UserAccountAuthenticationError: If the username does not exist or the
                password does not match, or the account was changed or deleted while
                the password was being verified.
            UserAccountsDatabaseError: If retrieving or updating the account in the
                database fails.
        """
