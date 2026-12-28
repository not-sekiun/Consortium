import hmac

import grpc

from consortium.server.grpc.agent_generator_bridge_servicer import (
    AgentGeneratorBridgeServicer,
)
from consortium.server.grpc.generated import provider_pb2_grpc as pb2_grpc
from consortium.server.grpc.listener_bridge_servicer import ListenerBridgeServicer
from consortium.server.grpc.provider_control_servicer import ProviderControlServicer
from consortium.server.models.server_models import GrpcConfigModel
from consortium.server.services.remote_providers_service import RemoteProvidersService


# Refuses every call to the server that does not have the token.
class _TokenInterceptor(grpc.aio.ServerInterceptor):
    def __init__(self, token: str):
        self._authorization = f"Bearer {token}".encode()

    async def intercept_service(self, continuation, handler_call_details):
        metadata = dict(handler_call_details.invocation_metadata)
        authorization = metadata.get("authorization", "").encode()
        if hmac.compare_digest(authorization, self._authorization):
            return await continuation(handler_call_details)
        # Fits every kind of call. One for unary requests would first wait for a message.
        return grpc.stream_stream_rpc_method_handler(self._refuse)

    async def _refuse(self, request_iterator, context: grpc.aio.ServicerContext):
        await context.abort(
            grpc.StatusCode.UNAUTHENTICATED,
            "The call needs the metadata `authorization: Bearer <token>`, with the "
            "token of the server.",
        )


# The caller stops the server it gets.
async def start_grpc_server(
    grpc_config: GrpcConfigModel,
    remote_providers_service: RemoteProvidersService,
) -> grpc.aio.Server:
    # Keeps gRPC initialized until the process ends. It would otherwise shut down with its
    # last server, and wait forever for its polling thread if that has died. On Windows it
    # does when it still gets an event after the event loop was closed.
    grpc.aio.init_grpc_aio()
    auth, ssl = grpc_config.auth, grpc_config.ssl
    server = grpc.aio.server(
        interceptors=(
            [_TokenInterceptor(token=auth.token.get_secret_value())]
            if auth.mode == "token"
            else []
        ),
        # On Linux gRPC shares a port that another gRPC server is using, unless told not to.
        options=[("grpc.so_reuseport", 0)],
    )
    pb2_grpc.add_ProviderControlServicer_to_server(
        ProviderControlServicer(
            remote_providers_service=remote_providers_service,
            heartbeat_timeout_seconds=grpc_config.heartbeat_timeout_seconds,
        ),
        server,
    )
    pb2_grpc.add_AgentGeneratorBridgeServicer_to_server(
        AgentGeneratorBridgeServicer(
            remote_providers_service=remote_providers_service,
            max_payload_bytes=grpc_config.max_payload_bytes,
            read_timeout_seconds=grpc_config.heartbeat_timeout_seconds,
        ),
        server,
    )
    pb2_grpc.add_ListenerBridgeServicer_to_server(
        ListenerBridgeServicer(
            remote_providers_service=remote_providers_service,
            max_payload_bytes=grpc_config.max_payload_bytes,
            read_timeout_seconds=grpc_config.heartbeat_timeout_seconds,
        ),
        server,
    )
    host = grpc_config.local_host
    # An IPv6 address needs brackets before a port.
    if ":" in host:
        host = f"[{host}]"
    address = f"{host}:{grpc_config.local_port}"
    if ssl.keyfile is None:
        server.add_insecure_port(address)
    else:
        requires_client_certificate = auth.mode == "mtls"
        credentials = grpc.ssl_server_credentials(
            [(ssl.keyfile.read_bytes(), ssl.certfile.read_bytes())],
            root_certificates=(
                ssl.client_ca_file.read_bytes() if requires_client_certificate else None
            ),
            require_client_auth=requires_client_certificate,
        )
        server.add_secure_port(address, credentials)
    await server.start()
    return server
