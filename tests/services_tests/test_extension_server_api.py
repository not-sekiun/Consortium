"""The server's implementation of the extension-facing server API.

These check the contract an extension relies on: that every documented operation is
implemented, reaches the right service, and raises the documented server API errors
rather than requiring the server's own exception classes.
"""

import inspect
import pathlib
import uuid

import pytest

from consortium.framework.services import (
    AgentGeneratorsAPI,
    EventsAPI,
    EventType,
    ListenersAPI,
    ReleaseInfo,
    ServerAPI,
)
from consortium.framework.services.errors import (
    AlreadySubscribedError,
    NotFoundError,
    NotSubscribedError,
    ServerAPIError,
)
from consortium.server.extension_server_api import ExtensionServerAPI
from consortium.server.models.logging_models import LoggingConfigModel
from consortium.server.models.server_models import ServerConfigModel
from consortium.server.server_services import build_server_services


@pytest.fixture
def server_api(tmp_path) -> ServerAPI:
    services = build_server_services(
        server_config=ServerConfigModel(local_host="127.0.0.1", local_port=0),
        logging_config=LoggingConfigModel(),
        server_data_directory=tmp_path / "data",
    )
    return services.to_extension_services().server_api


@pytest.mark.parametrize(
    "protocol", [ServerAPI, ListenersAPI, AgentGeneratorsAPI, EventsAPI]
)
def test_every_documented_member_has_a_docstring(protocol):
    # The protocols are what an extension author reads on hover and in the reference,
    # so an undocumented member is a gap in the API.
    assert inspect.getdoc(protocol)
    for name, member in vars(protocol).items():
        if name.startswith("_"):
            continue
        target = member.fget if isinstance(member, property) else member
        assert inspect.getdoc(target), f"{protocol.__name__}.{name} has no docstring"


def test_the_server_api_implements_every_protocol(server_api):
    # The adapters subclass the protocols, so a missing method would leave it abstract
    # and make instantiation fail; this pins that they were instantiated at all.
    # The protocols are not runtime-checkable, so check the declared bases instead.
    assert isinstance(server_api, ExtensionServerAPI)
    for api, protocol in (
        (server_api, ServerAPI),
        (server_api.listeners, ListenersAPI),
        (server_api.agent_generators, AgentGeneratorsAPI),
        (server_api.events, EventsAPI),
    ):
        assert protocol in type(api).__mro__
    for api in (
        server_api,
        server_api.listeners,
        server_api.agent_generators,
        server_api.events,
    ):
        assert not getattr(type(api), "__abstractmethods__", frozenset())


def test_installation_facts_are_given_in_the_api_types(server_api):
    assert isinstance(server_api.release, ReleaseInfo)
    assert isinstance(server_api.consortium_root, pathlib.Path)
    assert (server_api.consortium_root / "pyproject.toml").is_file()


def test_unknown_listeners_and_templates_raise_not_found(server_api):
    with pytest.raises(NotFoundError):
        server_api.listeners.get(uuid.uuid4())
    with pytest.raises(NotFoundError):
        server_api.listeners.create_from_template(uuid.uuid4(), parameters={})


def test_unknown_agent_generators_and_templates_raise_not_found(server_api):
    with pytest.raises(NotFoundError):
        server_api.agent_generators.get(uuid.uuid4())
    with pytest.raises(NotFoundError):
        server_api.agent_generators.create_from_template(uuid.uuid4(), parameters={})


@pytest.mark.anyio
async def test_starting_and_stopping_an_unknown_listener_raises_not_found(server_api):
    with pytest.raises(NotFoundError):
        await server_api.listeners.start(uuid.uuid4())
    with pytest.raises(NotFoundError):
        await server_api.listeners.stop(uuid.uuid4())


def test_subscribing_twice_and_unsubscribing_unknown_handlers_are_refused(server_api):
    async def handler(event):
        pass

    server_api.events.subscribe(EventType.START_SERVER, handler)
    with pytest.raises(AlreadySubscribedError):
        server_api.events.subscribe(EventType.START_SERVER, handler)

    server_api.events.unsubscribe(EventType.START_SERVER, handler)
    with pytest.raises(NotSubscribedError):
        server_api.events.unsubscribe(EventType.START_SERVER, handler)


def test_server_api_errors_keep_the_servers_detailed_message(server_api):
    listener_id = uuid.uuid4()
    with pytest.raises(ServerAPIError) as exc_info:
        server_api.listeners.get(listener_id)
    assert str(listener_id) in str(exc_info.value)
