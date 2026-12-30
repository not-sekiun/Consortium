import asyncio
import re
import uuid
from collections.abc import Collection
from typing import TYPE_CHECKING

from loguru import logger

from consortium.api.models.user_account_models import (
    MAX_PASSWORD_LENGTH,
    USERNAME_PATTERN,
    UserAccountSort,
)
from consortium.framework._core.logger_type import LoggerType
from consortium.framework.objects.user_account_objects import UserAccount
from consortium.framework.service_exceptions.collection_service_exceptions import (
    InvalidPageError,
)
from consortium.framework.service_exceptions.user_accounts_service_exceptions import (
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
from consortium.framework.services.user_accounts_service import (
    UserAccountsServiceProtocol,
)
from consortium.server.database.user_accounts_database import UserAccountsDatabase
from consortium.server.exceptions.infrastructure_exceptions.database_exceptions import (
    BaseDatabaseError,
    DatabaseIntegrityError,
    DatabaseReferenceNotFoundError,
)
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
from consortium.server.utils.uuid_utils import (
    canonicalize_uuid,
    normalize_uuid,
    parse_uuid,
)

if TYPE_CHECKING:
    from consortium.server.services.users_service import UsersService


class UserAccountsService(UserAccountsServiceProtocol):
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
    async def get(
        self,
        user_account_id: str | uuid.UUID,
    ) -> UserAccount:
        try:
            user_account = await self._user_accounts_database.find(
                user_account_id=user_account_id,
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
    async def get_by_username(self, username: str) -> UserAccount:
        try:
            user_account = await self._user_accounts_database.find_by_username(
                username=username,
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
        if limit is not None and limit < 1:
            raise InvalidPageError(parameter="limit", minimum=1)
        if offset is not None and offset < 0:
            raise InvalidPageError(parameter="offset", minimum=0)

        if role_id is None:
            parsed_role_id = None
        else:
            parsed_role_id = parse_uuid(value=role_id)
            if parsed_role_id is None:
                self._logger.debug(
                    "Retrieved no user accounts: role ID filter {} is not a valid UUID",
                    role_id,
                )
                return []

        parsed_ids = None
        if ids is not None:
            parsed_ids = [
                parsed_id
                for value in ids
                if (parsed_id := parse_uuid(value=value)) is not None
            ]

        try:
            user_accounts = await self._user_accounts_database.get_all(
                role_id=parsed_role_id,
                ids=parsed_ids,
                id_prefix=id_prefix,
                search=search,
                sort=sort,
                limit=limit,
                offset=offset,
            )
        except BaseDatabaseError as exc:
            raise UserAccountsDatabaseError(
                operation="retrieve all user accounts",
                underlying_error=exc.message,
            ) from exc
        self._logger.debug(
            "Retrieved user accounts ({} user account(s) retrieved)",
            len(user_accounts),
        )
        return user_accounts

    @log_and_propagate_error_on_service_method
    async def create(
        self,
        username: str,
        password: str,
        role_id: str | uuid.UUID,
    ) -> UserAccount:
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
                user_account = await self._user_accounts_database.create(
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
    async def update(
        self,
        user_account_id: str | uuid.UUID,
        username: str | None = None,
        password: str | None = None,
        role_id: str | uuid.UUID | None = None,
        current_password: str | None = None,
    ) -> UserAccount:
        async with self._account_lock:
            # Calling the `get()` method will implicitly
            # check to see if the user account ID is valid.
            user_account = await self.get(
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
                        existing_user_account = (
                            await self._user_accounts_database.find_by_username(
                                username=username,
                            )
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
                    updated_user_account = await self._user_accounts_database.update(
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
                active_users = self._users_service.get_all_by_user_account_id(
                    user_account_id=updated_user_account.user_account_id,
                )
                for active_user in active_users:
                    active_user.user_account = updated_user_account
                if username_changed or role_changed:
                    self._users_service.publish_updated(users=active_users)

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
    async def delete(
        self,
        user_account_id: str | uuid.UUID,
    ) -> None:
        async with self._account_lock:
            user_account = await self.get(
                user_account_id=user_account_id,
            )
            try:
                deleted = await self._user_accounts_database.delete(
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
            self._users_service.delete_all_by_user_account_id(
                user_account_id=user_account.user_account_id,
            )
        self._logger.info("Deleted user account: {}", user_account)
        self._logger.debug("- {!r}", user_account)

    @log_and_propagate_error_on_service_method
    async def authenticate(
        self,
        username: str,
        password: str,
    ) -> UserAccount:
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
            user_account = await self.get_by_username(username=username)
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
                user_account = await self.get(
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

    # Upgrades a stored hash made with outdated parameters. Call under the lock.
    async def _rehash_password(
        self, user_account: UserAccount, password: str
    ) -> UserAccount:
        new_password_hash = await hash_password(password)
        try:
            updated_user_account = await self._user_accounts_database.update(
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
        for active_user in self._users_service.get_all_by_user_account_id(
            user_account_id=updated_user_account.user_account_id,
        ):
            active_user.user_account = updated_user_account
        # Never log password values or hashes.
        self._logger.info("Upgraded the password hash for {}", updated_user_account)
        return updated_user_account
