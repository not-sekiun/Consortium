import pytest

from consortium.api.models.enums import UserPermissions
from consortium.api.permission_groups import PERMISSION_GROUPS, expand_permissions


# Fails when a new permission is not added to a domain.
def test_every_permission_is_in_exactly_one_domain():
    grouped = [
        permission
        for name, permissions in PERMISSION_GROUPS.items()
        if ":" in name
        for permission in permissions
    ]
    assert sorted(grouped) == sorted(set(UserPermissions) - {UserPermissions.ALL})


def test_no_group_grants_all():
    assert UserPermissions.ALL not in frozenset().union(*PERMISSION_GROUPS.values())


def test_expanding_a_domain_an_action_and_both():
    listeners = set(expand_permissions(names=["listeners"]))
    read = set(expand_permissions(names=["read"]))

    assert UserPermissions.START_LISTENER in listeners
    assert UserPermissions.READ_ALL_AGENTS not in listeners
    assert UserPermissions.READ_ALL_AGENTS in read
    assert UserPermissions.START_LISTENER not in read
    assert set(expand_permissions(names=["listeners:read"])) == listeners & read


def test_groups_mix_with_permissions_without_duplicates():
    assert expand_permissions(
        names=["server", "READ_SERVER_CONFIG", "CREATE_ROLE", "ALL"]
    ) == ["ALL", "CREATE_ROLE", "READ_SERVER_CONFIG", "READ_SERVER_RELEASE"]


def test_revealing_a_credential_secret_is_not_in_the_read_group():
    # The secret-reveal permission uses the REVEAL_ verb, not READ_, so neither the broad
    # `read` group nor `credentials:read` grants plaintext secret access. A read-only
    # auditor role built with `-p read` must not be able to reveal secrets.
    assert UserPermissions.REVEAL_CREDENTIAL_SECRET not in expand_permissions(
        names=["read"]
    )
    assert UserPermissions.REVEAL_CREDENTIAL_SECRET not in expand_permissions(
        names=["credentials:read"]
    )
    assert UserPermissions.READ_CREDENTIAL in expand_permissions(
        names=["credentials:read"]
    )
    assert UserPermissions.REVEAL_CREDENTIAL_SECRET in expand_permissions(
        names=["credentials"]
    )


@pytest.mark.parametrize("name", ["FLY", "", "all", "LISTENERS", "server:delete"])
def test_an_unknown_name_is_refused(name):
    with pytest.raises(ValueError, match="Unknown permission"):
        expand_permissions(names=["listeners", name])
