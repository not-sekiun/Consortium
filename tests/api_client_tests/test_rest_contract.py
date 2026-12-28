import io
import uuid

import pytest

from consortium.api.exceptions import RestAPIOperationError, RestAPIProtocolError
from consortium.api.models.agent_generator_models import AgentGeneratorModel
from consortium.api.models.agent_template_models import AgentTemplateModel
from consortium.api.models.enums import (
    StageSourceType,
    StageStatus,
    State,
    UserPermissions,
)
from consortium.api.models.listener_models import ListenerModel
from consortium.api.models.listener_template_models import ListenerTemplateModel
from consortium.api.models.repository_models import AssetModel
from consortium.api.models.role_models import RoleModel
from consortium.api.models.server_models import ReleaseModel, ServerConfigResponseModel
from consortium.api.models.stage_models import StageModel
from consortium.api.models.user_account_models import UserAccountModel
from consortium.api.models.user_models import UserModel
from consortium.api.models.websocket_ticket_models import WebsocketTicketModel
from consortium.api.rest import RestAPI

pytestmark = pytest.mark.anyio


async def test_server_routes_return_their_models(admin_api: RestAPI):
    assert isinstance(await admin_api.get_server_release(), ReleaseModel)
    assert isinstance(await admin_api.get_server_config(), ServerConfigResponseModel)
    ticket = await admin_api.issue_websocket_ticket()
    assert isinstance(ticket, WebsocketTicketModel)
    assert ticket.ticket and ticket.time_to_live_seconds > 0


async def test_listing_routes_return_lists_of_models(admin_api: RestAPI):
    # Every listing validates as its model list, empty or not.
    for listing in (
        admin_api.get_all_listener_templates,
        admin_api.get_all_listeners,
        admin_api.get_all_agent_templates,
        admin_api.get_all_agent_generators,
        admin_api.get_all_remote_providers,
        admin_api.get_all_agents,
        admin_api.get_all_tasks,
        admin_api.get_all_users,
        admin_api.get_all_user_accounts,
        admin_api.get_all_roles,
        admin_api.get_all_assets,
        admin_api.get_all_artifacts,
        admin_api.get_all_payloads,
        admin_api.get_all_stages,
    ):
        assert isinstance(await listing(), list)

    assert all(isinstance(role, RoleModel) for role in await admin_api.get_all_roles())
    assert all(isinstance(user, UserModel) for user in await admin_api.get_all_users())


async def test_own_user_and_account(admin_api: RestAPI):
    me = await admin_api.get_own_user()
    assert isinstance(me, UserModel)
    assert me.user_account.username == "admin"
    by_id = await admin_api.get_user(str(me.user_id))
    # The second request is itself activity on the session.
    assert by_id.datetime_last_active > me.datetime_last_active
    assert by_id == me.model_copy(
        update={"datetime_last_active": by_id.datetime_last_active}
    )

    renamed = await admin_api.update_own_user("contract-admin")
    assert isinstance(renamed, UserModel)
    assert renamed.display_name == "contract-admin"

    account = await admin_api.get_own_user_account()
    assert isinstance(account, UserAccountModel)
    assert account.username == "admin"


async def test_role_and_user_account_lifecycle(admin_api: RestAPI):
    name = f"CONTRACT_{uuid.uuid4().hex[:8].upper()}"
    role = await admin_api.create_role(
        name=name,
        description="contract test role",
        permissions=[UserPermissions.READ_SERVER_RELEASE],
    )
    assert isinstance(role, RoleModel)
    assert role.permissions == [UserPermissions.READ_SERVER_RELEASE]
    assert await admin_api.get_role(str(role.role_id)) == role
    updated = await admin_api.update_role(str(role.role_id), description="updated")
    assert updated.description == "updated"

    username = f"contract-{uuid.uuid4().hex[:8]}"
    account = await admin_api.create_user_account(
        username=username,
        password="contract-password",
        role_id=str(role.role_id),
    )
    assert isinstance(account, UserAccountModel)
    assert account.role.role_id == role.role_id
    fetched = await admin_api.get_user_account(str(account.user_account_id))
    assert fetched.username == username
    renamed = await admin_api.update_user_account(
        str(account.user_account_id), username=f"{username}-renamed"
    )
    assert renamed.username == f"{username}-renamed"

    await admin_api.delete_user_account(str(account.user_account_id))
    await admin_api.delete_role(str(role.role_id))
    with pytest.raises(RestAPIOperationError) as exc_info:
        await admin_api.get_role(str(role.role_id))
    assert exc_info.value.status_code == 404


async def test_asset_lifecycle(admin_api: RestAPI):
    asset = await admin_api.upload_asset(
        file_object=io.BytesIO(b"contract asset"),
        is_directory=False,
        name="contract.txt",
        description="contract test asset",
    )
    assert isinstance(asset, AssetModel)
    assert asset.data.user_account is not None
    assert asset.data.user_account.username == "admin"
    assert asset.data.resolved_user_account is not None

    resource_id = str(asset.resource_id)
    assert (await admin_api.get_asset(resource_id)).name == "contract.txt"
    updated = await admin_api.update_asset(resource_id, description="updated")
    assert updated.description == "updated"
    downloaded = b"".join(
        [chunk async for chunk in admin_api.download_asset(resource_id)]
    )
    assert downloaded == b"contract asset"
    await admin_api.delete_asset(resource_id)


async def test_stage_lifecycle(admin_api: RestAPI):
    asset = await admin_api.upload_asset(
        file_object=io.BytesIO(b"contract stage bytes"),
        is_directory=False,
        name="stage.bin",
    )
    try:
        stage = await admin_api.create_stage(
            source_type=StageSourceType.ASSET,
            resource_id=asset.resource_id,
            key=f"contract/{uuid.uuid4().hex[:8]}",
            name="Contract Stage",
            max_downloads=2,
        )
        assert isinstance(stage, StageModel)
        assert stage.status is StageStatus.ACTIVE
        assert await admin_api.get_stage(stage.stage_id) == stage
        assert any(
            s.stage_id == stage.stage_id for s in await admin_api.get_all_stages()
        )

        updated = await admin_api.update_stage(
            stage_id=stage.stage_id,
            name="Renamed Contract Stage",
            key=None,
            max_downloads=None,
        )
        assert updated.name == "Renamed Contract Stage"
        assert updated.key is None
        assert updated.max_downloads is None

        await admin_api.delete_stage(stage.stage_id)
        with pytest.raises(RestAPIOperationError) as exc_info:
            await admin_api.get_stage(stage.stage_id)
        assert exc_info.value.status_code == 404
    finally:
        await admin_api.delete_asset(str(asset.resource_id))


async def test_listener_lifecycle(admin_api: RestAPI, load_mock_listener_profiles):
    template = next(
        template
        for template in await admin_api.get_all_listener_templates()
        if template.label == "consortium.listeners.mock_1"
    )
    assert isinstance(template, ListenerTemplateModel)
    template = await admin_api.get_listener_template(str(template.listener_template_id))
    listener = await admin_api.create_listener(
        str(template.listener_template_id),
        {name: option.default_value for name, option in template.options.items()},
        name="contract-listener",
    )
    assert isinstance(listener, ListenerModel)
    assert listener.creating_listener_template.label == template.label

    try:
        fetched = await admin_api.get_listener(listener.listener_id, limit=5)
        assert fetched.listener_id == listener.listener_id
        updated = await admin_api.update_listener(
            listener.listener_id, description="updated"
        )
        assert updated.description == "updated"
    finally:
        await admin_api.delete_listener(listener.listener_id)


async def test_agent_generator_lifecycle(admin_api: RestAPI, load_mock_agent_profiles):
    template = next(
        template
        for template in await admin_api.get_all_agent_templates()
        if template.label == "consortium.agents.mock_1"
    )
    assert isinstance(template, AgentTemplateModel)
    generator = await admin_api.create_agent_generator(
        str(template.agent_template_id),
        {name: option.default_value for name, option in template.options.items()},
        name="contract-generator",
    )
    assert isinstance(generator, AgentGeneratorModel)
    assert isinstance(generator.status.state, State)
    try:
        fetched = await admin_api.get_agent_generator(generator.agent_generator_id)
        assert fetched.agent_generator_id == generator.agent_generator_id
    finally:
        await admin_api.delete_agent_generator(generator.agent_generator_id)


async def test_a_response_that_does_not_match_its_model_is_a_protocol_error(
    admin_api: RestAPI,
):
    # /server/release answers with a ReleaseModel, which is not a ticket.
    with pytest.raises(RestAPIProtocolError, match="did not match the expected schema"):
        await admin_api._request_model("GET", "/server/release", WebsocketTicketModel)
