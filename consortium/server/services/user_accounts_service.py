import asyncio
import functools
import json
import uuid
from pathlib import Path
from typing import TYPE_CHECKING

from loguru import logger
from pydantic import ValidationError

from consortium.server.database.user_accounts_database import UserAccountsDatabase
from consortium.server.exceptions.infrastructure_exceptions.database_exceptions import (
    BaseDatabaseError,
    DatabaseIntegrityError,
)
from consortium.server.exceptions.service_exceptions.user_accounts_service_exceptions import (
    EmptyUserAccountPasswordError,
    EmptyUserAccountUsernameError,
    InvalidUserAccountRoleError,
    UserAccountAuthenticationError,
    UserAccountIDNotFoundError,
    UserAccountsDatabaseError,
    UserAccountsFileDuplicateUsernamesError,
    UserAccountsFileEncodingError,
    UserAccountsFileJSONError,
    UserAccountsFileSchemaError,
    UserAccountsFileSystemError,
    UserAccountUsernameAlreadyExistsError,
    UserAccountUsernameNotFoundError,
)
from consortium.server.models.logging_models import LoggerType
from consortium.server.models.user_account_models import (
    PersistentUserAccountsFileModel,
    UserAccountModel,
)
from consortium.server.services.authorization_service import AuthorizationService
from consortium.server.services.logging_service import LoggingService
from consortium.server.utils import (
    format_validation_error,
    log_and_propagate_error_on_service_method,
    normalize_uuid,
    wrap_filesystem_errors,
)

if TYPE_CHECKING:
    from consortium.server.services.users_service import UsersService

# This module reports every filesystem fault through `UserAccountsFileSystemError`, so the
# error type is bound once here rather than repeated at each call site. Decoding
# failures describe the file's text rather than the filesystem operation carrying it.
_wrap_filesystem_errors = functools.partial(
    wrap_filesystem_errors,
    UserAccountsFileSystemError,
)


class UserAccountsService:
    def __init__(
        self,
        authorization_service: AuthorizationService,
        users_service: UsersService,
        logging_service: LoggingService,
        user_accounts_database: UserAccountsDatabase,
    ) -> None:
        self._authorization_service = authorization_service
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
    ) -> UserAccountModel:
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
    async def get_user_account_by_username(self, username: str) -> UserAccountModel:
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
    async def get_all_user_accounts(self) -> list[UserAccountModel]:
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
        role: str,
    ) -> UserAccountModel:
        """Creates a new user account and persists it in the database.

        Args:
            username: The username for the new account. Must be non-empty and
                unique.
            password: The password for the new account. Must be non-empty.
            role: The role to assign to the new account.

        Returns:
            The newly created user account.

        Raises:
            EmptyUserAccountUsernameError: If `username` is empty.
            EmptyUserAccountPasswordError: If `password` is empty.
            InvalidUserAccountRoleError: If `role` is not a valid user role value.
            UserAccountUsernameAlreadyExistsError: If an account with the given username
                already exists.
            UserAccountsDatabaseError: If creating the account in the database fails.
        """
        if not username:
            raise EmptyUserAccountUsernameError._during_user_account_creation()
        if not password:
            raise EmptyUserAccountPasswordError._during_user_account_creation()
        if role not in self._authorization_service.get_all_roles():
            raise InvalidUserAccountRoleError._during_user_account_creation(role=role)
        user_account = UserAccountModel(
            username=username,
            password=password,
            role=role,
        )
        async with self._account_lock:
            try:
                user_account = await self._user_accounts_database.create_user_account(
                    user_account_model=user_account,
                )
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
        role: str | None = None,
        current_password: str | None = None,
    ) -> UserAccountModel:
        """Updates a user account's username, password, and/or role.

        Only fields that are not `None` are updated. A field submitted with the value
        the account already holds is a no op: it is validated, then left unchanged and
        unlogged. Submitting an account's own username is therefore accepted rather than
        reported as a conflict.

        The update is atomic: either every supplied field is applied or, when an
        exception is raised, none is.

        When `current_password` is given, it must match the account's password at the
        moment the update is applied, so a concurrent password change cannot be
        overwritten by a request that only knew the earlier password.

        This method only mutates the account fields and does not revoke active
        sessions; callers compose session revocation via `UsersService` according to
        their own policy.

        Args:
            user_account_id: The ID of the user account to update.
            username: The new username. When `None`, the username is not changed.
            password: The new password. When `None`, the password is not changed.
            role: The new role. When `None`, the role is not changed.
            current_password: The password the caller claims the account currently
                has. When `None`, no password check is made.

        Returns:
            The updated user account, whether or not any field changed.

        Raises:
            UserAccountAuthenticationError: If `current_password` is given and does not
                match the account's password. Nothing is changed.
            UserAccountIDNotFoundError: If no user account with the given ID exists.
            EmptyUserAccountUsernameError: If `username` is an empty string.
            EmptyUserAccountPasswordError: If `password` is an empty string.
            InvalidUserAccountRoleError: If `role` is not a valid user role value.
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
            if (
                current_password is not None
                and current_password != user_account.password
            ):
                raise UserAccountAuthenticationError()

            # Validate every supplied field before changing the account so a failed
            # update cannot leave an earlier field mutated.
            if username is not None:
                if not username:
                    raise EmptyUserAccountUsernameError._during_user_account_modification(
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
            if role is not None:
                if role not in self._authorization_service.get_all_roles():
                    raise InvalidUserAccountRoleError._during_user_account_modification(
                        user_account_str=str(user_account),
                        role=role,
                    )

            username_changed = (
                username is not None and username != user_account.username
            )
            password_changed = (
                password is not None and password != user_account.password
            )
            role_changed = role is not None and role != user_account.role
            updated_user_account = user_account
            if username_changed or password_changed or role_changed:
                try:
                    updated_user_account = await self._user_accounts_database.update_user_account_by_user_account_id(
                        user_account_id=user_account.user_account_id,
                        username=username if username_changed else None,
                        password=password if password_changed else None,
                        role=role if role_changed else None,
                    )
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
                user_account.role,
                role,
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
    ) -> UserAccountModel:
        """Validates a username and password against registered user accounts.

        Args:
            username: The username to authenticate.
            password: The password to validate.

        Returns:
            The authenticated user account.

        Raises:
            UserAccountAuthenticationError: If the username does not exist or the
                password does not match.
            UserAccountsDatabaseError: If retrieving the account from the database fails.
        """
        async with self._account_lock:
            try:
                user_account = await self.get_user_account_by_username(
                    username=username
                )
            except UserAccountUsernameNotFoundError:
                raise UserAccountAuthenticationError() from None
            if user_account.password != password:
                raise UserAccountAuthenticationError()

        self._logger.debug("Authenticated user account: {!r}", user_account)

        return user_account

    @log_and_propagate_error_on_service_method
    async def load_user_accounts_from_user_accounts_file(
        self,
        user_accounts_filepath: Path,
    ) -> list[UserAccountModel]:
        """Reads user accounts from a JSON file and persists them in the database.

        Delegates parsing to `read_user_accounts_from_user_accounts_file` and then
        registers each parsed account.

        Args:
            user_accounts_filepath: Path to the JSON file to read accounts from.

        Returns:
            The list of user accounts loaded from the file.

        Raises:
            UserAccountsFileSystemError: If the file cannot be read, for example because
                it does not exist, the process lacks read permission, or the path points
                to a directory.
            UserAccountsFileEncodingError: If the file's bytes are not valid UTF-8.
            UserAccountsFileJSONError: If the file is not valid JSON.
            UserAccountsFileSchemaError: If the JSON does not follow the expected schema,
                including when an entry is missing a required field, carries an empty
                username or password, or carries an unrecognised field.
            InvalidUserAccountRoleError: If an entry's role is not one of the roles
                currently registered with the authorization service.
            UserAccountUsernameAlreadyExistsError: If a username from the file conflicts
                with an already-registered account.
            UserAccountsFileDuplicateUsernamesError: If the file itself contains
                duplicate usernames.
            UserAccountsDatabaseError: If checking existing accounts or creating accounts
                in the database fails.
        """
        async with self._account_lock:
            new_user_accounts = await self.read_user_accounts_from_user_accounts_file(
                user_accounts_filepath=user_accounts_filepath,
            )
            for user_account in new_user_accounts:
                try:
                    await self._user_accounts_database.create_user_account(
                        user_account_model=user_account,
                    )
                except DatabaseIntegrityError:
                    raise UserAccountUsernameAlreadyExistsError._during_user_accounts_file_loading(
                        path=str(user_accounts_filepath),
                        username=user_account.username,
                    ) from None
                except BaseDatabaseError as exc:
                    raise UserAccountsDatabaseError(
                        operation="create the user account",
                        underlying_error=exc.message,
                    ) from exc
                self._logger.debug("Loaded user account: {!r}", user_account)
            return new_user_accounts

    @log_and_propagate_error_on_service_method
    async def read_user_accounts_from_user_accounts_file(
        self,
        user_accounts_filepath: Path,
    ) -> list[UserAccountModel]:
        """Reads and validates user accounts from a JSON file without registering them.

        Validates the file path, JSON structure, and schema. Checks that usernames are
        unique against both existing registered accounts and entries within the file
        itself.

        Args:
            user_accounts_filepath: Path to the JSON file to read accounts from.

        Returns:
            The list of parsed user accounts.

        Raises:
            UserAccountsFileSystemError: If the file cannot be read, for example because
                it does not exist, the process lacks read permission, or the path points
                to a directory.
            UserAccountsFileEncodingError: If the file's bytes are not valid UTF-8.
            UserAccountsFileJSONError: If the file is not valid JSON.
            UserAccountsFileSchemaError: If the JSON does not follow the expected schema,
                including when an entry is missing a required field, carries an empty
                username or password, or carries an unrecognised field.
            InvalidUserAccountRoleError: If an entry's role is not one of the roles
                currently registered with the authorization service.
            UserAccountUsernameAlreadyExistsError: If a username from the file conflicts
                with an already-registered account.
            UserAccountsFileDuplicateUsernamesError: If the file itself contains
                duplicate usernames.
            UserAccountsDatabaseError: If retrieving existing accounts from the database
                fails.
        """
        # A missing file is deliberately left to `open()` below: `FileNotFoundError` is
        # self-explanatory once wrapped, and checking first would only add a syscall and a
        # window in which the file can disappear between the check and the open. A
        # directory does need the check, because the `OSError` it produces does not name
        # the real problem on every platform.
        if user_accounts_filepath.is_dir():
            raise UserAccountsFileSystemError._path_is_a_directory(
                operation="read the user accounts file",
                path=str(user_accounts_filepath),
            )

        self._logger.debug("Reading user accounts from: {}", user_accounts_filepath)
        # The encoding is pinned rather than left to the platform default so that a file
        # written on one machine reads back identically on another. Usernames are the
        # persistent identifier for an account, so a locale-dependent decode would not
        # merely garble a display string, it would change who an entry refers to.
        with _wrap_filesystem_errors(
            operation="read the user accounts file",
            path=user_accounts_filepath,
        ):
            try:
                with user_accounts_filepath.open("r", encoding="utf-8") as file:
                    data = file.read()
            except UnicodeDecodeError as exc:
                raise UserAccountsFileEncodingError(
                    path=str(user_accounts_filepath),
                    underlying_error=f"{type(exc).__name__}: {exc}",
                ) from None

        try:
            json_data = json.loads(data)
        except json.JSONDecodeError:
            raise UserAccountsFileJSONError(
                path=str(user_accounts_filepath),
            ) from None

        # One validation pass covers the top level array, every entry in it and the
        # non-empty constraints on each field. This replaced a JSON schema that declared
        # `properties` without `required`, so an entry missing a field passed validation
        # and then escaped as a raw `pydantic.ValidationError` from the model
        # construction below.
        try:
            persistent_user_accounts = PersistentUserAccountsFileModel.model_validate(
                json_data,
            ).root
        except ValidationError as exc:
            raise UserAccountsFileSchemaError(
                path=str(user_accounts_filepath),
                validation_error_message=format_validation_error(exc=exc),
            ) from None

        # Roles are validated separately from the file's own shape because the valid set
        # is whatever the authorization service loaded from the role permissions file at
        # runtime, which a static model cannot express. Checking them here also keeps the
        # file loading path agreeing with `create_user_account`, which has always
        # validated against the same source.
        valid_roles = self._authorization_service.get_all_roles()

        existing_usernames = [
            user_account.username for user_account in await self.get_all_user_accounts()
        ]
        new_usernames = []
        new_user_accounts = []
        for persistent_user_account in persistent_user_accounts:
            if persistent_user_account.role not in valid_roles:
                raise InvalidUserAccountRoleError._during_user_accounts_file_loading(
                    path=str(user_accounts_filepath),
                    username=persistent_user_account.username,
                    role=persistent_user_account.role,
                )
            # The model guarantees the usernames and passwords are not empty strings, so
            # we do not need to check for that condition here.
            new_user_account = UserAccountModel(
                username=persistent_user_account.username,
                password=persistent_user_account.password,
                role=persistent_user_account.role,
            )
            if new_user_account.username in existing_usernames:
                raise UserAccountUsernameAlreadyExistsError._during_user_accounts_file_loading(
                    path=str(user_accounts_filepath),
                    username=new_user_account.username,
                )
            # Reject duplicates within the file before loading any accounts into the DB.
            if new_user_account.username in new_usernames:
                raise UserAccountsFileDuplicateUsernamesError(
                    path=str(user_accounts_filepath),
                    duplicate_username=new_user_account.username,
                )
            new_usernames.append(new_user_account.username)
            self._logger.debug("Read user account: {}", new_user_account)
            new_user_accounts.append(new_user_account)

        self._logger.debug(
            "Read user accounts from user accounts file ({} user account(s) read)",
            len(new_user_accounts),
        )
        return new_user_accounts
