import datetime
import uuid
from collections.abc import AsyncIterator

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from consortium.api.models.enums import UserPermissions
from consortium.framework.service_exceptions.authorization_service_exceptions import (
    EmptyRoleNameError,
    RoleIDNotFoundError,
    RoleInUseError,
    RoleNameAlreadyExistsError,
)
from consortium.framework.service_exceptions.collection_service_exceptions import (
    InvalidPageError,
)
from consortium.server.database.engine import create_session_factory
from consortium.server.database.roles_database import RolesDatabase
from consortium.server.database.user_accounts_database import UserAccountsDatabase
from consortium.server.services.authorization_service import AuthorizationService
from consortium.server.services.events_service import EventsService
from consortium.server.services.logging_service import LoggingService
from consortium.server.services.users_service import UsersService
from tests.database_helpers import create_in_memory_test_engine

pytestmark = pytest.mark.anyio

READ_ALL_USERS = UserPermissions.READ_ALL_USERS
READ_OWN_USER = UserPermissions.READ_OWN_USER


@pytest.fixture
async def engine() -> AsyncIterator[AsyncEngine]:
    engine = await create_in_memory_test_engine()
    try:
        yield engine
    finally:
        await engine.dispose()


@pytest.fixture
def users_service() -> UsersService:
    return UsersService(
        events_service=EventsService(),
        logging_service=LoggingService(),
        session_lifetime=datetime.timedelta(hours=24),
    )


@pytest.fixture
def service(engine: AsyncEngine, users_service: UsersService) -> AuthorizationService:
    return AuthorizationService(
        users_service=users_service,
        roles_database=RolesDatabase(
            session_factory=create_session_factory(engine=engine)
        ),
    )


async def test_create_role_dedupes_permissions_and_grants_them(
    service: AuthorizationService,
):
    role = await service.create_role(
        name="AUDITOR",
        description="Reads users.",
        permissions=[READ_OWN_USER, READ_ALL_USERS, READ_OWN_USER],
    )

    assert role.name == "AUDITOR"
    assert role.description == "Reads users."
    assert role.permissions == tuple(sorted({READ_OWN_USER, READ_ALL_USERS}))
    assert await service.get_role(role_id=role.role_id) == role
    assert await service.get_role(role_id=str(role.role_id)) == role
    assert service.has_permission(role_id=role.role_id, permission=READ_ALL_USERS)


async def test_create_role_rejects_empty_and_duplicate_names(
    service: AuthorizationService,
):
    for blank in ("", "   "):
        with pytest.raises(EmptyRoleNameError):
            await service.create_role(name=blank, description="", permissions=[])
    role = await service.create_role(name="AUDITOR", description="", permissions=[])
    with pytest.raises(EmptyRoleNameError):
        await service.update_role(role_id=role.role_id, name=" 	")
    with pytest.raises(RoleNameAlreadyExistsError):
        await service.create_role(name="AUDITOR", description="", permissions=[])


async def test_get_all_roles_is_ordered_by_name(service: AuthorizationService):
    for name in ("ZULU", "ALPHA", "MIKE"):
        await service.create_role(name=name, description="", permissions=[])

    assert [role.name for role in await service.get_all_roles()] == [
        "ALPHA",
        "MIKE",
        "ZULU",
    ]


@pytest.mark.parametrize(
    "role_id", ["not-a-uuid", "00000000-0000-4000-8000-000000000001"]
)
async def test_get_role_by_unknown_id_raises(
    service: AuthorizationService, role_id: str
):
    with pytest.raises(RoleIDNotFoundError):
        await service.get_role(role_id=role_id)


async def test_update_role_changes_only_given_fields_and_permission_checks(
    service: AuthorizationService,
):
    role = await service.create_role(
        name="AUDITOR", description="Reads users.", permissions=[READ_ALL_USERS]
    )

    renamed = await service.update_role(role_id=role.role_id, name="AUDIT")
    assert (renamed.name, renamed.description) == ("AUDIT", "Reads users.")

    updated = await service.update_role(
        role_id=role.role_id, permissions=[READ_OWN_USER]
    )
    assert updated.permissions == (READ_OWN_USER,)
    assert not service.has_permission(role_id=role.role_id, permission=READ_ALL_USERS)
    assert service.has_permission(role_id=role.role_id, permission=READ_OWN_USER)


async def test_all_grants_every_permission_until_it_is_removed(
    service: AuthorizationService,
):
    role = await service.create_role(
        name="ROOT", description="", permissions=[UserPermissions.ALL]
    )

    # Saved as it is, so that it also covers permissions added later.
    assert role.permissions == (UserPermissions.ALL,)
    assert all(
        service.has_permission(role_id=role.role_id, permission=permission)
        for permission in UserPermissions
    )

    await service.update_role(role_id=role.role_id, permissions=[READ_OWN_USER])
    assert not service.has_permission(role_id=role.role_id, permission=READ_ALL_USERS)


async def test_update_role_rejects_unknown_id_and_bad_names(
    service: AuthorizationService,
):
    role = await service.create_role(name="AUDITOR", description="", permissions=[])
    await service.create_role(name="OTHER", description="", permissions=[])

    with pytest.raises(RoleIDNotFoundError):
        await service.update_role(role_id=uuid.uuid4(), name="X")
    with pytest.raises(EmptyRoleNameError):
        await service.update_role(role_id=role.role_id, name="")
    with pytest.raises(RoleNameAlreadyExistsError):
        await service.update_role(role_id=role.role_id, name="OTHER")


async def test_delete_role_revokes_its_permissions(service: AuthorizationService):
    role = await service.create_role(
        name="AUDITOR", description="", permissions=[READ_ALL_USERS]
    )

    await service.delete_role(role_id=role.role_id)

    assert not service.has_permission(role_id=role.role_id, permission=READ_ALL_USERS)
    with pytest.raises(RoleIDNotFoundError):
        await service.get_role(role_id=role.role_id)
    with pytest.raises(RoleIDNotFoundError):
        await service.delete_role(role_id=role.role_id)


async def test_delete_role_held_by_an_account_raises(
    service: AuthorizationService, engine: AsyncEngine
):
    role = await service.create_role(name="AUDITOR", description="", permissions=[])
    await UserAccountsDatabase(
        session_factory=create_session_factory(engine=engine)
    ).create(username="alice", password_hash="pw", role_id=role.role_id)

    with pytest.raises(RoleInUseError):
        await service.delete_role(role_id=role.role_id)
    assert await service.get_role(role_id=role.role_id) == role


async def test_load_roles_picks_up_roles_written_by_another_process(
    service: AuthorizationService, engine: AsyncEngine, users_service: UsersService
):
    other_process = AuthorizationService(
        users_service=users_service,
        roles_database=RolesDatabase(
            session_factory=create_session_factory(engine=engine)
        ),
    )
    role = await other_process.create_role(
        name="AUDITOR", description="", permissions=[READ_ALL_USERS]
    )
    assert not service.has_permission(role_id=role.role_id, permission=READ_ALL_USERS)

    await service.load_roles()

    assert service.has_permission(role_id=role.role_id, permission=READ_ALL_USERS)


async def test_role_list_is_searched_sorted_and_paged_in_the_database(
    service: AuthorizationService,
):
    zulu = await service.create_role(
        name="Zulu", description="100% access", permissions=[]
    )
    alpha = await service.create_role(name="alpha", description="a_b", permissions=[])
    mike = await service.create_role(name="Mike", description="axb", permissions=[])

    for filters, expected in (
        # By name, ignoring case.
        ({}, [alpha, mike, zulu]),
        ({"sort": "-name"}, [zulu, mike, alpha]),
        ({"search": "MIK"}, [mike]),
        ({"search": "access"}, [zulu]),
        ({"search": "%"}, [zulu]),
        ({"search": "a_b"}, [alpha]),
        ({"ids": [zulu.role_id, str(alpha.role_id).upper()]}, [alpha, zulu]),
        ({"ids": []}, []),
        ({"ids": ["not-a-uuid"]}, []),
        ({"id_prefix": str(mike.role_id)}, [mike]),
        ({"id_prefix": "xyz"}, []),
        ({"limit": 1, "offset": 1}, [mike]),
    ):
        assert await service.get_all_roles(**filters) == expected, filters

    with pytest.raises(InvalidPageError):
        await service.get_all_roles(limit=0)
