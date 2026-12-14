import asyncio
import io

import pytest
from pydantic import SecretStr

from consortium.api.events import WebsocketsEventsAPI
from consortium.api.exceptions import ServerWebsocketsAPIErrorResponseError
from consortium.api.models.enums import EventType
from consortium.api.models.event_models import EventMessageModel
from consortium.api.rest import RestAPI

pytestmark = pytest.mark.anyio


@pytest.fixture
async def events_api(admin_api: RestAPI):
    async with WebsocketsEventsAPI(rest_api=admin_api) as api:
        yield api


async def test_event_listings_are_event_types(events_api: WebsocketsEventsAPI):
    assert set(await events_api.get_all_events()) == set(EventType)
    assert await events_api.get_subscribed_events() == []
    assert set(await events_api.get_unsubscribed_events()) == set(EventType)


async def test_subscribed_handlers_receive_event_models(
    events_api: WebsocketsEventsAPI, admin_api: RestAPI
):
    received: asyncio.Queue[EventMessageModel] = asyncio.Queue()

    async def on_asset_created(message: EventMessageModel) -> None:
        await received.put(message)

    await events_api.subscribe_to_event(EventType.ASSET_CREATED, on_asset_created)
    assert await events_api.get_subscribed_events() == [EventType.ASSET_CREATED]

    asset = await admin_api.upload_asset(
        file_object=io.BytesIO(b"event"), is_directory=False, name="event.txt"
    )
    try:
        message = await asyncio.wait_for(received.get(), 5)
        assert isinstance(message, EventMessageModel)
        assert message.event_type is EventType.ASSET_CREATED
    finally:
        await admin_api.delete_asset_by_resource_id(str(asset.resource_id))

    await events_api.unsubscribe_from_event(EventType.ASSET_CREATED, on_asset_created)
    assert await events_api.get_subscribed_events() == []


async def test_an_error_response_raises(events_api: WebsocketsEventsAPI):
    with pytest.raises(ServerWebsocketsAPIErrorResponseError, match="INVALID_EVENT"):
        await events_api.subscribe_to_event("NOT_AN_EVENT", lambda message: None)


async def test_combined_async_context_managers_connect_and_disconnect(server_port):
    async with (
        RestAPI(
            username="admin",
            password=SecretStr("admin"),
            remote_host="127.0.0.1",
            remote_port=server_port,
        ) as rest_api,
        WebsocketsEventsAPI(rest_api=rest_api) as events_api,
    ):
        assert rest_api.logged_in
        assert events_api.connected
        assert set(await events_api.get_all_events()) == set(EventType)

    assert not events_api.connected
    assert not rest_api.logged_in


async def test_combined_async_context_managers_disconnect_on_error(server_port):
    with pytest.raises(RuntimeError, match="boom"):
        async with (
            RestAPI(
                username="admin",
                password=SecretStr("admin"),
                remote_host="127.0.0.1",
                remote_port=server_port,
            ) as rest_api,
            WebsocketsEventsAPI(rest_api=rest_api) as events_api,
        ):
            assert rest_api.logged_in
            assert events_api.connected
            raise RuntimeError("boom")

    assert not events_api.connected
    assert not rest_api.logged_in
