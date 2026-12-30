from unittest.mock import MagicMock

from consortium.server.objects.remote_provider_objects import RemoteProvider
from consortium.server.services.remote_providers_service import RemoteProvidersService


def test_remote_provider_list_is_filtered_searched_and_paged_in_the_order_connected():
    service = RemoteProvidersService(
        release_service=MagicMock(),
        agent_handlers_service=MagicMock(),
        agent_templates_service=MagicMock(),
        listener_templates_service=MagicMock(),
        payloads_service=MagicMock(),
        get_extension_services=MagicMock(),
    )
    first, second = (
        RemoteProvider(
            provider_name=name, protocol_version="1", remote_address="127.0.0.1"
        )
        for name in ("zulu", "alpha")
    )
    service.add(remote_provider=first)
    service.add(remote_provider=second)

    for filters, expected in (
        ({}, [first, second]),
        ({"ids": [second.provider_id]}, [second]),
        ({"id_prefix": str(first.provider_id)}, [first]),
        ({"search": "ALPH"}, [second]),
        ({"limit": 1, "offset": 1}, [second]),
    ):
        assert service.get_all(**filters) == expected, filters
