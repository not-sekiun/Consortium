"""The REPL's REST API: `consortium.api.rest.RestAPI` returning raw JSON.

Temporary adapter. The REPL still reads responses as dicts, and is migrated to the typed
models one area at a time; this module is deleted once that is done. It hands back the
response JSON unvalidated, exactly as the REPL received it before the transport moved to
`consortium.api`.
"""

from typing import Any

from pydantic import TypeAdapter

from consortium.api.rest import RestAPI as _TypedRestAPI


class RestAPI(_TypedRestAPI):
    def _decode_response(self, adapter: TypeAdapter[Any], payload: Any) -> Any:
        return payload
