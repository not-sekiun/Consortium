"""The REPL's REST API: `consortium.api.rest.RestAPI` returning raw JSON.

Temporary adapter. The REPL still reads responses as dicts, and is migrated to the typed
models one area at a time; this module is deleted once that is done. It hands back the
response JSON unvalidated, exactly as the REPL received it before the transport moved to
`consortium.api`. Migrated code calls through `typed`, which returns the models.
"""

import functools
import inspect
from contextvars import ContextVar
from typing import Any, cast

from pydantic import TypeAdapter

from consortium.api.rest import RestAPI as _TypedRestAPI

# Set for the duration of a call made through `RestAPI.typed`. A context variable,
# rather than an attribute, so a typed call never changes what a concurrent raw call on
# the same object returns.
_decode_typed: ContextVar[bool] = ContextVar("_decode_typed", default=False)


class RestAPI(_TypedRestAPI):
    @property
    def typed(self) -> _TypedRestAPI:
        """This same logged-in REST API, returning the typed models."""
        return cast(_TypedRestAPI, _TypedView(self))

    def _decode_response(self, adapter: TypeAdapter[Any], payload: Any) -> Any:
        if _decode_typed.get():
            return super()._decode_response(adapter, payload)
        return payload


class _TypedView:
    def __init__(self, rest_api: RestAPI) -> None:
        self._rest_api = rest_api

    def __getattr__(self, name: str) -> Any:
        attribute = getattr(self._rest_api, name)
        if not inspect.iscoroutinefunction(attribute):
            return attribute

        @functools.wraps(attribute)
        async def call_typed(*args: Any, **kwargs: Any) -> Any:
            token = _decode_typed.set(True)
            try:
                return await attribute(*args, **kwargs)
            finally:
                _decode_typed.reset(token)

        return call_typed
