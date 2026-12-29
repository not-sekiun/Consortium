import asyncio
import io

import pytest

from consortium.api.events import WebsocketsEventsAPI
from consortium.api.exceptions import WebsocketsEventsErrorResponseError
from consortium.api.models.enums import EventType
from consortium.api.models.event_models import (
    EventMessageModel,
    EventsWebsocketErrorCode,
)
from consortium.api.rest import RestAPI
from tests.api_client_tests.conftest import rest_api_as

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
        await admin_api.delete_asset(str(asset.resource_id))

    await events_api.unsubscribe_from_event(EventType.ASSET_CREATED, on_asset_created)
    assert await events_api.get_subscribed_events() == []


async def test_an_error_response_raises(events_api: WebsocketsEventsAPI):
    with pytest.raises(WebsocketsEventsErrorResponseError, match="INVALID_EVENT"):
        await events_api.subscribe_to_event("NOT_AN_EVENT", lambda message: None)


async def test_a_forbidden_event_raises_an_error_that_names_it(server_port):
    async with (
        rest_api_as(server_port, "spectator") as rest_api,
        WebsocketsEventsAPI(rest_api=rest_api) as events_api,
    ):
        with pytest.raises(WebsocketsEventsErrorResponseError) as exc_info:
            await events_api.subscribe_to_events(
                dict.fromkeys(
                    [EventType.CHANNEL_OPENED, EventType.AGENT_REGISTERED],
                    lambda message: None,
                )
            )
    assert [(error.code, error.detail) for error in exc_info.value.errors] == [
        (
            EventsWebsocketErrorCode.FORBIDDEN_EVENT_TYPE_ERROR,
            {"event": EventType.CHANNEL_OPENED},
        )
    ]


async def test_subscribing_to_permitted_events_leaves_out_the_forbidden_ones(
    server_port,
):
    async def ignore(message: EventMessageModel) -> None:
        pass

    async with (
        rest_api_as(server_port, "spectator") as rest_api,
        WebsocketsEventsAPI(rest_api=rest_api) as events_api,
    ):
        permitted = await events_api.subscribe_to_permitted_events(
            {EventType.CHANNEL_OPENED: ignore, EventType.AGENT_REGISTERED: ignore}
        )
        assert permitted == {EventType.AGENT_REGISTERED: ignore}
        assert await events_api.get_subscribed_events() == [EventType.AGENT_REGISTERED]

        with pytest.raises(WebsocketsEventsErrorResponseError, match="INVALID_EVENT"):
            await events_api.subscribe_to_permitted_events({"NOT_AN_EVENT": ignore})


async def test_combined_async_context_managers_connect_and_disconnect(server_port):
    async with (
        RestAPI(
            username="admin",
            password="admin",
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
                password="admin",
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
