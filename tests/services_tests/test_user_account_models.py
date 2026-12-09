import uuid

from consortium.server.models.request_body_models import (
    CreateUserAccountRequestBodyModel,
)
from consortium.server.models.request_data_models import (
    PasswordUpdateRequestDataModel,
    UpdateOwnUserAccountRequestDataModel,
    UpdateUserAccountByUserAccountIDRequestDataModel,
)
from consortium.server.models.role_models import RoleReferenceModel
from consortium.server.models.user_account_models import UserAccountModel
from consortium.server.objects.role_objects import RoleReference
from consortium.server.objects.user_account_objects import UserAccount

_ROLE = RoleReferenceModel(role_id=uuid.uuid4(), name="ADMIN", description="")

# The password field is marked repr=False so that reprs of an account (and of anything
# that reprs one, such as a User) never leak the plaintext password into logs.


def test_user_account_model_repr_omits_password():
    model = UserAccountModel(
        user_account_id=uuid.uuid4(),
        username="operator",
        password="super-secret-password",
        role=_ROLE,
    )

    representation = repr(model)

    assert "super-secret-password" not in representation
    assert "operator" in representation


def test_internal_user_account_repr_omits_password():
    account = UserAccount(
        user_account_id=uuid.uuid4(),
        username="operator",
        password="super-secret-password",
        role=RoleReference(role_id=_ROLE.role_id, name="ADMIN", description=""),
    )

    representation = repr(account)

    assert "super-secret-password" not in representation
    assert "operator" in representation


def test_user_account_request_models_repr_omit_passwords():
    old_secret = "old-super-secret-password"
    new_secret = "new-super-secret-password"
    models = [
        CreateUserAccountRequestBodyModel(
            username="operator",
            password=new_secret,
            role_id=_ROLE.role_id,
        ),
        PasswordUpdateRequestDataModel(
            old_password=old_secret,
            new_password=new_secret,
        ),
        UpdateOwnUserAccountRequestDataModel(
            username="operator",
            password=PasswordUpdateRequestDataModel(
                old_password=old_secret,
                new_password=new_secret,
            ),
        ),
        UpdateUserAccountByUserAccountIDRequestDataModel(
            username="operator",
            password=new_secret,
            role_id=_ROLE.role_id,
        ),
    ]

    for model in models:
        rendered = repr(model)
        assert old_secret not in rendered
        assert new_secret not in rendered
