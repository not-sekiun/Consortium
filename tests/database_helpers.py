from sqlalchemy.ext.asyncio import AsyncEngine

from consortium.framework.objects.user_account_objects import UserAccount
from consortium.server.database.database_models import Base
from consortium.server.database.engine import _create_in_memory_engine
from consortium.server.server_services import ServerServices

# A new database has no accounts, so tests that log in create these. Each holds the
# default role of the same name in upper case.
TEST_ACCOUNT_USERNAMES = ("admin", "operator", "spectator")


async def create_in_memory_test_engine(create_tables: bool = True) -> AsyncEngine:
    engine = _create_in_memory_engine(show_query_values=False)
    if create_tables:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
    return engine


async def create_test_accounts(
    services: ServerServices, usernames: tuple[str, ...] = TEST_ACCOUNT_USERNAMES
) -> list[UserAccount]:
    """Creates the test accounts (password = username) on a started database."""
    roles = {
        role.name: role for role in await services.authorization_service.get_all_roles()
    }
    return [
        await services.user_accounts_service.create_user_account(
            username=username,
            password=username,
            role_id=roles[username.upper()].role_id,
        )
        for username in usernames
    ]
