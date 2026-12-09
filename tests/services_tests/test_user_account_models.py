import uuid

from consortium.api.models.role_models import RoleReferenceModel
from consortium.api.models.user_account_models import UserAccountModel
from consortium.server.models.request_body_models import (
    CreateUserAccountRequestBodyModel,
)
from consortium.server.models.request_data_models import (
    PasswordUpdateRequestDataModel,
    UpdateOwnUserAccountRequestDataModel,
    UpdateUserAccountByUserAccountIDRequestDataModel,
)
from consortium.server.objects.role_objects import RoleReference
from consortium.server.objects.user_account_objects import UserAccount

_ROLE = RoleReferenceModel(role_id=uuid.uuid4(), name="ADMIN", description="")

# The password hash field is marked repr=False so that reprs of an account (and of
# anything that reprs one, such as a User) never leak the hash into logs.


def test_user_account_model_has_no_password_field():
    assert "password" not in UserAccountModel.model_fields
    assert "password_hash" not in UserAccountModel.model_fields


def test_internal_user_account_repr_omits_password_hash():
    account = UserAccount(
        user_account_id=uuid.uuid4(),
        username="operator",
        password_hash="super-secret-hash",
        role=RoleReference(role_id=_ROLE.role_id, name="ADMIN", description=""),
    )

    representation = repr(account)

    assert "super-secret-hash" not in representation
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
