import asyncio
import json
import struct

from aiohttp import WSMsgType, web

from consortium.framework.agents import Payload
from consortium.framework.listeners import (
    BaseListener,
    RegistrationMessageModel,
    TaskOutputMessageModel,
)
from consortium.framework.object_exceptions import (
    AgentRegistrationDeniedError,
    AgentTypeResolutionError,
    RepositoryResourceFileSystemError,
)
from consortium.framework.service_exceptions import (
    AgentNotFoundError,
    StagingServiceError,
)
from consortium.framework.signal_exceptions import ListenerStartError

_MAX_PAYLOAD_SIZE = 100 * 1024 * 1024
_MAX_WS_MESSAGE_SIZE = _MAX_PAYLOAD_SIZE + 1024 * 1024
_REGISTRATION_TIMEOUT_SECONDS = 30.0
_WS_CLOSE_UNAUTHORIZED = 4401


def _encode_binary_envelope(message_json: dict, payload_bytes: bytes) -> bytes:
    """Pack a JSON metadata header and raw binary payload into one binary WS frame.

    Wire layout: ``[4-byte big-endian uint32 json_len][utf-8 json][raw payload]``.
    """
    json_bytes = json.dumps(message_json).encode("utf-8")
    return struct.pack(">I", len(json_bytes)) + json_bytes + payload_bytes


def _decode_binary_envelope(frame: bytes) -> tuple[bytes, bytes]:
    if len(frame) < 4:
        raise ValueError("Binary WebSocket frame shorter than 4-byte length prefix.")
    json_len = struct.unpack(">I", frame[:4])[0]
    if 4 + json_len > len(frame):
        raise ValueError("Binary WebSocket frame JSON length exceeds frame size.")
    return frame[4 : 4 + json_len], frame[4 + json_len :]


class Listener(BaseListener):
    async def on_started(self) -> None:
        await self.event_logger.info("Starting WebSocket listener...")

        local_host = self.parameters["local_host"]
        local_port = self.parameters["local_port"]
        ws_url_paths = self.parameters["ws_url_paths"]
        heartbeat = self.parameters.get("heartbeat", 30.0)
        enable_staging = self.parameters.get("enable_staging", False)
        staging_url_path_prefixes = self.parameters.get(
            "staging_url_path_prefixes", ["/stage"]
        )

        app = web.Application(client_max_size=16 * 1024 * 1024)
        active_websockets: set[web.WebSocketResponse] = set()
        self.environment.active_websockets = active_websockets

        def reject_http(request, reason, *args):
            self.logger.warning(
                "Rejected client {}: " + reason + " Responded with 401 Unauthorized.",
                request.remote,
                *args,
            )
            return web.Response(status=401)

        async def reject_ws(ws, request, reason, *args):
            self.logger.warning(
                "Rejected WebSocket client {}: " + reason + " Closing connection.",
                request.remote,
                *args,
            )
            if not ws.closed:
                await ws.close(code=_WS_CLOSE_UNAUTHORIZED)

        async def handle_ws_connection(request: web.Request) -> web.StreamResponse:
            ws = web.WebSocketResponse(
                heartbeat=heartbeat if heartbeat and heartbeat > 0 else None,
                max_msg_size=_MAX_WS_MESSAGE_SIZE,
            )
            await ws.prepare(request)
            active_websockets.add(ws)
            agent_id: str | None = None
            try:
                # Step 1: Receive and validate the initial registration frame.
                try:
                    reg_msg = await asyncio.wait_for(
                        ws.receive(),
                        timeout=_REGISTRATION_TIMEOUT_SECONDS,
                    )
                except TimeoutError:
                    await reject_ws(ws, request, "timed out before registering.")
                    return ws

                if reg_msg.type == WSMsgType.TEXT:
                    raw_reg = reg_msg.data.encode("utf-8", errors="surrogatepass")
                elif reg_msg.type == WSMsgType.BINARY:
                    raw_reg = reg_msg.data
                else:
                    await reject_ws(ws, request, "closed before sending registration.")
                    return ws

                try:
                    registration = RegistrationMessageModel.from_json(raw_reg)
                except ValueError:
                    await reject_ws(
                        ws, request, "sent a malformed or invalid registration."
                    )
                    return ws

                observed = {}
                if not registration.endpoint:
                    observed["endpoint"] = request.remote
                if registration.remote_ip is None:
                    observed["remote_ip"] = request.remote
                if observed:
                    registration = registration.model_copy(update=observed)

                try:
                    agent = await self.services.connected_agents.register(
                        registration_message=registration,
                    )
                except AgentTypeResolutionError:
                    if registration.agent_type:
                        await reject_ws(
                            ws,
                            request,
                            "registered with an invalid agent type: {}.",
                            registration.agent_type,
                        )
                    else:
                        await reject_ws(
                            ws,
                            request,
                            "registered with an invalid payload ID: {}.",
                            registration.payload_id,
                        )
                    return ws
                except AgentRegistrationDeniedError as exc:
                    await reject_ws(
                        ws,
                        request,
                        "registration was denied: {}",
                        exc.message,
                    )
                    return ws

                agent_id = str(agent.agent_id)
                self.logger.info(
                    "Agent {} connected over WebSocket from: {}",
                    str(agent),
                    request.remote,
                )
                await ws.send_json({"agent_id": agent_id})

                # Step 2: Run concurrent server->agent push and agent->server receive loops.
                async def push_loop() -> None:
                    try:
                        async for task_message in self.services.connected_agents.drain_task_messages_sequential(
                            agent_id=agent_id,
                        ):
                            if ws.closed:
                                return
                            if task_message.payload is None:
                                await ws.send_json(task_message.to_json())
                            else:
                                payload_bytes = await task_message.payload.read()
                                await ws.send_bytes(
                                    _encode_binary_envelope(
                                        task_message.to_json(),
                                        payload_bytes,
                                    )
                                )
                    except AgentNotFoundError:
                        await reject_ws(
                            ws,
                            request,
                            "agent {} was deregistered.",
                            agent_id,
                        )

                async def recv_loop() -> None:
                    async for msg in ws:
                        if msg.type == WSMsgType.TEXT:
                            raw_json = msg.data.encode("utf-8", errors="surrogatepass")
                            payload = None
                        elif msg.type == WSMsgType.BINARY:
                            try:
                                raw_json, raw_payload = _decode_binary_envelope(
                                    msg.data
                                )
                            except ValueError:
                                await reject_ws(
                                    ws, request, "sent a malformed binary frame."
                                )
                                return
                            if len(raw_payload) > _MAX_PAYLOAD_SIZE:
                                await reject_ws(
                                    ws,
                                    request,
                                    "posted a payload over the {} byte maximum.",
                                    _MAX_PAYLOAD_SIZE,
                                )
                                return
                            payload = Payload.from_bytes(raw_payload)
                        elif msg.type in (
                            WSMsgType.CLOSE,
                            WSMsgType.CLOSING,
                            WSMsgType.CLOSED,
                            WSMsgType.ERROR,
                        ):
                            return
                        else:
                            continue

                        try:
                            output = TaskOutputMessageModel.from_json(
                                raw_json,
                                payload=payload,
                            )
                        except ValueError:
                            await reject_ws(
                                ws, request, "posted a malformed task output message."
                            )
                            return

                        try:
                            await self.services.connected_agents.submit_task_message(
                                agent_id=agent_id,
                                task_output_message=output,
                            )
                        except AgentNotFoundError:
                            await reject_ws(
                                ws,
                                request,
                                "posted a result for unknown agent ID: {}.",
                                agent_id,
                            )
                            return

                push_task = asyncio.create_task(push_loop())
                recv_task = asyncio.create_task(recv_loop())
                try:
                    done, _ = await asyncio.wait(
                        {push_task, recv_task},
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                    # Surface any unexpected non-cancellation errors in logs only.
                    for task in done:
                        exc = task.exception()
                        if exc is not None and not isinstance(
                            exc, (ConnectionResetError, asyncio.CancelledError)
                        ):
                            self.logger.debug(
                                "WebSocket session for {} ended with error: {}",
                                agent_id,
                                exc,
                            )
                finally:
                    for task in (push_task, recv_task):
                        if not task.done():
                            task.cancel()
                    await asyncio.gather(
                        push_task,
                        recv_task,
                        return_exceptions=True,
                    )
            finally:
                active_websockets.discard(ws)
                # The agent registers as a new one when it reconnects, so nothing can
                # finish what this one was running.
                if agent_id is not None:
                    try:
                        await self.services.connected_agents.deregister(
                            agent_id=agent_id
                        )
                    except AgentNotFoundError:
                        pass
                if not ws.closed:
                    await ws.close()
            return ws

        async def handle_stage_request(request: web.Request) -> web.StreamResponse:
            stage_identifier = request.match_info["stage_identifier"]
            try:
                delivery = await self.services.staging.consume(
                    identifier=stage_identifier,
                    listener_id=self.listener_id,
                    metadata={"remote_ip": request.remote},
                )
            except StagingServiceError as exc:
                return reject_http(
                    request,
                    "failed to retrieve stage '{}': {}.",
                    stage_identifier,
                    exc.message,
                )
            except RepositoryResourceFileSystemError as exc:
                return reject_http(
                    request,
                    "encountered a filesystem error retrieving stage '{}': {}.",
                    stage_identifier,
                    exc.message,
                )

            async with delivery:
                response = web.StreamResponse(
                    status=200,
                    headers={
                        "Content-Type": delivery.content_type,
                        "Content-Length": str(delivery.size),
                    },
                )
                await response.prepare(request)
                async for chunk in delivery:
                    await response.write(chunk)
                await response.write_eof()
                return response

        for url_path in ws_url_paths:
            app.add_routes([web.get(url_path, handle_ws_connection)])

        if enable_staging:
            for prefix in staging_url_path_prefixes:
                normalized_prefix = prefix.rstrip("/") or "/"
                stage_route = (
                    "/{stage_identifier:.+}"
                    if normalized_prefix == "/"
                    else f"{normalized_prefix}/{{stage_identifier:.+}}"
                )
                app.add_routes([web.get(stage_route, handle_stage_request)])

        try:
            # Without handler cancellation, a connection that is lost while the receive
            # loop waits for a task to take a message goes unnoticed.
            self.environment.runner = web.AppRunner(app, handler_cancellation=True)
            await self.environment.runner.setup()
            site = web.TCPSite(self.environment.runner, local_host, local_port)
            await site.start()
            await self.event_logger.success(
                f"WebSocket listener started on {local_host}:{local_port}"
            )
        except OSError as exc:
            await self.event_logger.error(
                f"Listener was unable to bind to {local_host}:{local_port} due to the "
                f"following error: {exc}.",
            )
            raise ListenerStartError(
                f"Listener was unable to bind to {local_host}:{local_port} due to the "
                f"following error: {exc}.",
            ) from None

    async def on_running(self) -> None:
        await self.stop_event.wait()

    async def _shutdown_server(self) -> None:
        active = getattr(self.environment, "active_websockets", None)
        if active:
            for ws in list(active):
                if not ws.closed:
                    await ws.close()
        if hasattr(self.environment, "runner"):
            await self.environment.runner.cleanup()

    async def on_stopped(self) -> None:
        await self._shutdown_server()

    async def on_cancelled(self) -> None:
        await self._shutdown_server()
