import asyncio
import re
import uuid
from typing import TYPE_CHECKING

from loguru import logger

from consortium.api.models.user_account_models import (
    MAX_PASSWORD_LENGTH,
    USERNAME_PATTERN,
)
from consortium.server.database.user_accounts_database import UserAccountsDatabase
from consortium.server.exceptions.infrastructure_exceptions.database_exceptions import (
    BaseDatabaseError,
    DatabaseIntegrityError,
    DatabaseReferenceNotFoundError,
)
from consortium.server.exceptions.service_exceptions.user_accounts_service_exceptions import (
    EmptyUserAccountPasswordError,
    InvalidUserAccountRoleError,
    InvalidUserAccountUsernameError,
    UserAccountAuthenticationError,
    UserAccountIDNotFoundError,
    UserAccountPasswordTooLongError,
    UserAccountsDatabaseError,
    UserAccountUsernameAlreadyExistsError,
    UserAccountUsernameNotFoundError,
)
from consortium.server.models.logging_models import LoggerType
from consortium.server.objects.user_account_objects import UserAccount
from consortium.server.services.logging_service import LoggingService
from consortium.server.utils.error_utils import (
    log_and_propagate_error_on_service_method,
)
from consortium.server.utils.password_utils import (
    hash_password,
    needs_rehash,
    verify_dummy,
    verify_password,
)
from consortium.server.utils.uuid_utils import canonicalize_uuid, normalize_uuid

if TYPE_CHECKING:
    from consortium.server.services.users_service import UsersService


class UserAccountsService:
    def __init__(
        self,
        users_service: UsersService,
        logging_service: LoggingService,
        user_accounts_database: UserAccountsDatabase,
    ) -> None:
        self._users_service = users_service
        self._logging_service = logging_service
        self._user_accounts_database = user_accounts_database
        # Serializes account mutations and credential verification with in-memory
        # session updates/revocations so concurrent requests cannot apply stale
        # privileges to live sessions or race login against revocation.
        self._account_lock = asyncio.Lock()
        self._logger = logger.bind(
            logger_name=str(self), logger_type=LoggerType.SERVICE_LOGGER
        )
        self._logger.debug("Started {}", self)

    def __str__(self) -> str:
        return "User Accounts Service"

    def __repr__(self) -> str:
        return "UserAccountsService()"

    @log_and_propagate_error_on_service_method
    async def get_user_account_by_user_account_id(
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
            UserAccountsDatabaseError: If retrieving the account from the database fails.
        """
        try:
            user_account = (
                await self._user_accounts_database.get_user_account_by_user_account_id(
                    user_account_id=user_account_id,
                )
            )
        except BaseDatabaseError as exc:
            raise UserAccountsDatabaseError(
                operation="retrieve the user account",
                underlying_error=exc.message,
            ) from exc
        if user_account is None:
            raise UserAccountIDNotFoundError(
                user_account_id=normalize_uuid(value=user_account_id),
            )

        self._logger.debug("Retrieved user account: {!r}", user_account)
        return user_account

    @log_and_propagate_error_on_service_method
    async def get_user_account_by_username(self, username: str) -> UserAccount:
        """Returns a user account by its username.

        Args:
            username: The username of the account to retrieve.

        Returns:
            The requested user account.

        Raises:
            UserAccountUsernameNotFoundError: If no user account with the given username
                exists.
            UserAccountsDatabaseError: If retrieving the account from the database fails.
        """
        try:
            user_account = (
                await self._user_accounts_database.get_user_account_by_username(
                    username=username,
                )
            )
        except BaseDatabaseError as exc:
            raise UserAccountsDatabaseError(
                operation="retrieve the user account",
                underlying_error=exc.message,
            ) from exc
        if user_account is None:
            raise UserAccountUsernameNotFoundError(username=username)
        self._logger.debug("Retrieved user account: {!r}", user_account)
        return user_account

    @log_and_propagate_error_on_service_method
    async def get_all_user_accounts(self) -> list[UserAccount]:
        """Returns all registered user accounts.

        Returns:
            A list of all user accounts. Empty if none exist.

        Raises:
            UserAccountsDatabaseError: If retrieving accounts from the database fails.
        """
        try:
            all_user_accounts = (
                await self._user_accounts_database.get_all_user_accounts()
            )
        except BaseDatabaseError as exc:
            raise UserAccountsDatabaseError(
                operation="retrieve all user accounts",
                underlying_error=exc.message,
            ) from exc
        self._logger.debug(
            "Retrieved all user accounts ({} user account(s) retrieved)",
            len(all_user_accounts),
        )
        return all_user_accounts

    @log_and_propagate_error_on_service_method
    async def create_user_account(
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
            InvalidUserAccountUsernameError: If `username` is empty, starts or ends with a
                space, or contains anything but printable ASCII characters.
            EmptyUserAccountPasswordError: If `password` is empty.
            UserAccountPasswordTooLongError: If `password` is longer than
                `MAX_PASSWORD_LENGTH`.
            InvalidUserAccountRoleError: If no role has the ID `role_id`.
            UserAccountUsernameAlreadyExistsError: If an account with the given username
                already exists.
            UserAccountsDatabaseError: If creating the account in the database fails.
        """
        if not re.fullmatch(USERNAME_PATTERN, username):
            raise InvalidUserAccountUsernameError._during_user_account_creation()
        if not password:
            raise EmptyUserAccountPasswordError._during_user_account_creation()
        # Login refuses longer passwords, so an account with one could never log in.
        if len(password) > MAX_PASSWORD_LENGTH:
            raise UserAccountPasswordTooLongError._during_user_account_creation(
                max_length=MAX_PASSWORD_LENGTH,
            )
        # Hashing is slow, so it runs before the account lock is taken.
        password_hash = await hash_password(password)
        async with self._account_lock:
            try:
                user_account = await self._user_accounts_database.create_user_account(
                    username=username,
                    password_hash=password_hash,
                    role_id=role_id,
                )
            except DatabaseReferenceNotFoundError:
                raise InvalidUserAccountRoleError._during_user_account_creation(
                    role_id=normalize_uuid(value=role_id),
                ) from None
            except DatabaseIntegrityError:
                raise UserAccountUsernameAlreadyExistsError._during_user_account_creation(
                    username=username,
                ) from None
            except BaseDatabaseError as exc:
                raise UserAccountsDatabaseError(
                    operation="create the user account",
                    underlying_error=exc.message,
                ) from exc
        self._logger.info("Created new user account: {}", user_account)

        return user_account

    @log_and_propagate_error_on_service_method
    async def update_user_account_by_user_account_id(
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

        This method only mutates the account fields and does not revoke active
        sessions; callers compose session revocation via `UsersService` according to
        their own policy.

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
            InvalidUserAccountUsernameError: If `username` is empty, starts or ends with a
                space, or contains anything but printable ASCII characters.
            EmptyUserAccountPasswordError: If `password` is an empty string.
            UserAccountPasswordTooLongError: If `password` is longer than
                `MAX_PASSWORD_LENGTH`.
            InvalidUserAccountRoleError: If no role has the ID `role_id`.
            UserAccountUsernameAlreadyExistsError: If a different account already has
                the given username.
            UserAccountsDatabaseError: If retrieving or updating the account in the
                database fails.
        """
        async with self._account_lock:
            # Calling the `get_user_account_by_user_account_id()` method will implicitly
            # check to see if the user account ID is valid.
            user_account = await self.get_user_account_by_user_account_id(
                user_account_id=user_account_id,
            )

            # Checked under the account lock so it is against the password the write
            # replaces, not one read before a concurrent change.
            # No account can have a password longer than the maximum, so a longer
            # one is refused without the cost of hashing it.
            if current_password is not None and (
                len(current_password) > MAX_PASSWORD_LENGTH
                or not await verify_password(
                    user_account.password_hash, current_password
                )
            ):
                raise UserAccountAuthenticationError()

            # Validate every supplied field before changing the account so a failed
            # update cannot leave an earlier field mutated.
            if username is not None:
                if not re.fullmatch(USERNAME_PATTERN, username):
                    raise InvalidUserAccountUsernameError._during_user_account_modification(
                        user_account_str=str(user_account),
                    )
                if username != user_account.username:
                    try:
                        existing_user_account = await self._user_accounts_database.get_user_account_by_username(
                            username=username,
                        )
                    except BaseDatabaseError as exc:
                        raise UserAccountsDatabaseError(
                            operation="retrieve the user account",
                            underlying_error=exc.message,
                        ) from exc
                    if (
                        existing_user_account is not None
                        and existing_user_account.user_account_id
                        != user_account.user_account_id
                    ):
                        raise UserAccountUsernameAlreadyExistsError._during_user_account_modification(
                            user_account_str=str(user_account),
                            username=username,
                        )
            if password is not None:
                if not password:
                    raise EmptyUserAccountPasswordError._during_user_account_modification(
                        user_account_str=str(user_account),
                    )
                if len(password) > MAX_PASSWORD_LENGTH:
                    raise UserAccountPasswordTooLongError._during_user_account_modification(
                        user_account_str=str(user_account),
                        max_length=MAX_PASSWORD_LENGTH,
                    )

            username_changed = (
                username is not None and username != user_account.username
            )
            new_password_hash: str | None = None
            if password is not None and not await verify_password(
                user_account.password_hash, password
            ):
                new_password_hash = await hash_password(password)
            password_changed = new_password_hash is not None
            # The database checks the role exists as it writes, so an unknown ID is
            # reported by the update below.
            role_changed = role_id is not None and canonicalize_uuid(
                value=role_id
            ) != str(user_account.role.role_id)
            updated_user_account = user_account
            if username_changed or password_changed or role_changed:
                try:
                    updated_user_account = await self._user_accounts_database.update_user_account_by_user_account_id(
                        user_account_id=user_account.user_account_id,
                        username=username if username_changed else None,
                        password_hash=new_password_hash,
                        role_id=role_id if role_changed else None,
                    )
                except DatabaseReferenceNotFoundError:
                    raise InvalidUserAccountRoleError._during_user_account_modification(
                        user_account_str=str(user_account),
                        role_id=normalize_uuid(value=str(role_id)),
                    ) from None
                except DatabaseIntegrityError as exc:
                    if username is not None:
                        raise UserAccountUsernameAlreadyExistsError._during_user_account_modification(
                            user_account_str=str(user_account),
                            username=username,
                        ) from None
                    raise UserAccountsDatabaseError(
                        operation="update the user account",
                        underlying_error=exc.message,
                    ) from exc
                except BaseDatabaseError as exc:
                    raise UserAccountsDatabaseError(
                        operation="update the user account",
                        underlying_error=exc.message,
                    ) from exc
                if updated_user_account is None:
                    raise UserAccountIDNotFoundError(
                        user_account_id=normalize_uuid(value=user_account_id),
                    )
                for active_user in self._users_service.get_users_by_user_account_id(
                    user_account_id=updated_user_account.user_account_id,
                ):
                    active_user.user_account = updated_user_account

        if username_changed:
            self._logger.info(
                "Updated username for user account {} from '{}' to '{}'",
                updated_user_account,
                user_account.username,
                username,
            )
        if password_changed:
            # Never log account password values, even when secret logging is enabled.
            self._logger.info(
                "Updated password for user account {}",
                updated_user_account,
            )
        if role_changed:
            self._logger.info(
                "Updated role for {} from '{}' to '{}'",
                updated_user_account,
                user_account.role.name,
                updated_user_account.role.name,
            )
        return updated_user_account

    @log_and_propagate_error_on_service_method
    async def delete_user_account_by_user_account_id(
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
        async with self._account_lock:
            user_account = await self.get_user_account_by_user_account_id(
                user_account_id=user_account_id,
            )
            try:
                deleted = await self._user_accounts_database.delete_user_account_by_user_account_id(
                    user_account_id=user_account.user_account_id,
                )
            except BaseDatabaseError as exc:
                raise UserAccountsDatabaseError(
                    operation="delete the user account",
                    underlying_error=exc.message,
                ) from exc
            if not deleted:
                raise UserAccountIDNotFoundError(
                    user_account_id=normalize_uuid(value=user_account_id),
                )
            self._users_service.delete_users_by_user_account_id(
                user_account_id=user_account.user_account_id,
            )
        self._logger.info("Deleted user account: {}", user_account)
        self._logger.debug("- {!r}", user_account)

    @log_and_propagate_error_on_service_method
    async def authenticate_user_account_credentials(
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
            UserAccountsDatabaseError: If retrieving the account from the database fails.
        """
        # No account can have a longer password, and hashing an unbounded one would let
        # an unauthenticated caller spend the server's memory and CPU. The check does
        # not depend on the username, so it says nothing about which accounts exist.
        if len(password) > MAX_PASSWORD_LENGTH:
            raise UserAccountAuthenticationError()
        # The slow hash verification runs outside the account lock so logins do not
        # queue behind one another.
        try:
            # No account can have another username, and the database refuses text that
            # UTF-8 cannot encode with an error of its own.
            if not re.fullmatch(USERNAME_PATTERN, username):
                raise UserAccountUsernameNotFoundError(username=username)
            user_account = await self.get_user_account_by_username(username=username)
        except UserAccountUsernameNotFoundError:
            # Spend the same time as a real verify so unknown usernames are not
            # distinguishable by response time.
            await verify_dummy(password)
            raise UserAccountAuthenticationError() from None
        verified_password_hash = user_account.password_hash
        if not await verify_password(verified_password_hash, password):
            raise UserAccountAuthenticationError()

        async with self._account_lock:
            # A password change or deletion that ran during the verification wins over
            # this login.
            try:
                user_account = await self.get_user_account_by_user_account_id(
                    user_account_id=user_account.user_account_id,
                )
            except UserAccountIDNotFoundError:
                raise UserAccountAuthenticationError() from None
            if user_account.password_hash != verified_password_hash:
                raise UserAccountAuthenticationError()
            if needs_rehash(verified_password_hash):
                user_account = await self._rehash_password(
                    user_account=user_account, password=password
                )

        self._logger.debug("Authenticated user account: {!r}", user_account)

        return user_account

    async def _rehash_password(
        self, user_account: UserAccount, password: str
    ) -> UserAccount:
        """Upgrades a stored hash made with outdated parameters. Call under the lock."""
        new_password_hash = await hash_password(password)
        try:
            updated_user_account = await self._user_accounts_database.update_user_account_by_user_account_id(
                user_account_id=user_account.user_account_id,
                password_hash=new_password_hash,
            )
        except BaseDatabaseError as exc:
            raise UserAccountsDatabaseError(
                operation="update the user account",
                underlying_error=exc.message,
            ) from exc
        if updated_user_account is None:
            raise UserAccountAuthenticationError()
        for active_user in self._users_service.get_users_by_user_account_id(
            user_account_id=updated_user_account.user_account_id,
        ):
            active_user.user_account = updated_user_account
        # Never log password values or hashes.
        self._logger.info("Upgraded the password hash for {}", updated_user_account)
        return updated_user_account

    async def password_matches(self, user_account: UserAccount, password: str) -> bool:
        """Returns whether a plaintext password matches the account's stored hash."""
        # No account can have a longer password, so it is refused without hashing.
        if len(password) > MAX_PASSWORD_LENGTH:
            return False
        return await verify_password(user_account.password_hash, password)
