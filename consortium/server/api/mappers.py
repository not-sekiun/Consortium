# Maps the server's internal records to the wire models its routes return. Every field
# that crosses the wire is named here explicitly, so what a response exposes is a
# decision made in one place rather than inherited from an internal type.
from consortium.server.models.role_models import RoleModel, RoleReferenceModel
from consortium.server.models.user_account_models import UserAccountModel
from consortium.server.objects.role_objects import Role, RoleReference
from consortium.server.objects.user_account_objects import UserAccount


def role_reference_to_model(role: RoleReference) -> RoleReferenceModel:
    return RoleReferenceModel(
        role_id=role.role_id, name=role.name, description=role.description
    )


def role_to_model(role: Role) -> RoleModel:
    return RoleModel(
        role_id=role.role_id,
        name=role.name,
        description=role.description,
        permissions=list(role.permissions),
    )


def user_account_to_model(user_account: UserAccount) -> UserAccountModel:
    return UserAccountModel(
        user_account_id=user_account.user_account_id,
        username=user_account.username,
        # The account endpoints return the password on purpose: admins can read account
        # passwords. Once passwords are hashed, drop this field; a hash must never be
        # returned or logged.
        password=user_account.password,
        role=role_reference_to_model(role=user_account.role),
    )
