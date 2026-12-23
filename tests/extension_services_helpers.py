from dataclasses import fields
from typing import Any
from unittest.mock import MagicMock

from consortium.server.server_services import ExtensionServices


# Stand-in services for an extension object built outside the server: a real
# `ExtensionServices`, so the services of the objects it creates (a listener's, a
# generator's) can be derived from it, with a `MagicMock` for every service not given.
def make_extension_services(**services: Any) -> ExtensionServices:
    return ExtensionServices(
        **{
            field.name: services.pop(field.name, MagicMock())
            for field in fields(ExtensionServices)
        },
        **services,
    )
