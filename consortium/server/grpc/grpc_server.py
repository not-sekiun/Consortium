import grpc

from consortium.server.grpc.generated import generator_provider_pb2_grpc as pb2_grpc
from consortium.server.grpc.generator_bridge_servicer import GeneratorBridgeServicer
from consortium.server.grpc.listener_bridge_servicer import ListenerBridgeServicer
from consortium.server.grpc.provider_control_servicer import ProviderControlServicer
from consortium.server.models.server_models import GrpcConfigModel
from consortium.server.services.remote_providers_service import RemoteProvidersService


# The caller stops the server it gets.
async def start_grpc_server(
    grpc_config: GrpcConfigModel,
    remote_providers_service: RemoteProvidersService,
) -> grpc.aio.Server:
    # Keeps gRPC initialized until the process ends. It would otherwise shut down with its
    # last server, and wait forever for its polling thread if that has died. On Windows it
    # does when it still gets an event after the event loop was closed.
    grpc.aio.init_grpc_aio()
    server = grpc.aio.server(
        # On Linux gRPC shares a port that another gRPC server is using, unless told not to.
        options=[("grpc.so_reuseport", 0)]
    )
    pb2_grpc.add_ProviderControlServicer_to_server(
        ProviderControlServicer(
            remote_providers_service=remote_providers_service,
            heartbeat_timeout_seconds=grpc_config.heartbeat_timeout_seconds,
        ),
        server,
    )
    pb2_grpc.add_GeneratorBridgeServicer_to_server(
        GeneratorBridgeServicer(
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
    server.add_insecure_port(f"{host}:{grpc_config.local_port}")
    await server.start()
    return server
