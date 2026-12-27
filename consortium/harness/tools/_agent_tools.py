"""Agent and task inspection/management tools for Consortium servers."""

import asyncio
import contextlib
import math
from collections.abc import Awaitable, Callable, Mapping
from typing import Annotated, Any, Literal

from langchain.tools import BaseTool, tool
from pydantic import Field

from consortium.api.exceptions import (
    ConsortiumAPIError,
    RestAPIOperationError,
    WebsocketsAPIError,
)
from consortium.api.models.enums import EventType, TaskState
from consortium.api.models.event_models import EventMessageModel
from consortium.api.models.task_models import TaskModel
from consortium.api.rest import RestAPI
from consortium.harness.exceptions import HarnessError
from consortium.harness.permissions.capability import (
    CapabilityLookupStatus,
    CapabilityResolver,
)
from consortium.harness.permissions.policy import Classification, Classifier, Risk
from consortium.harness.permissions.tagging import risk
from consortium.harness.servers import Servers
from consortium.harness.tools._consortium_helpers import (
    EventLogLimit,
    EventLogOffset,
    ServerArgument,
    build_patch_payload,
    classify_id_call,
    error_json,
    format_operation_error,
    format_result,
    is_valid_uuid,
    run_api,
    server_phrase,
    summarize_agent,
    summarize_task,
)

type TaskStatusFilter = Literal[
    "QUEUED", "RUNNING", "SUCCEEDED", "FAILED", "ERRORED", "CANCELLED"
]

_DEFAULT_WAIT_SECONDS = 30.0
_MAX_WAIT_SECONDS = 300.0
_ZERO_WAIT_FETCH_TIMEOUT_SECONDS = 10.0
_POLL_INTERVAL_SECONDS = 1.0
_SAFETY_POLL_INTERVAL_SECONDS = 15.0
_TERMINAL_TASK_STATES = frozenset(
    {
        TaskState.SUCCEEDED,
        TaskState.FAILED,
        TaskState.ERRORED,
        TaskState.CANCELLED,
    }
)


def _build_classify_task_agent(
    capability_resolver: CapabilityResolver | None = None,
) -> Classifier:
    def _classify_task_agent(args: Mapping[str, Any]) -> Classification:
        raw_id = args.get("agent_id")
        if not is_valid_uuid(raw_id):
            return Classification(Risk.FORBIDDEN, "'agent_id' must be a valid UUID.")
        command = args.get("command")
        if not isinstance(command, str) or not command.strip():
            return Classification(
                Risk.FORBIDDEN, "'command' must be a non-empty string."
            )
        server = args.get("server")
        server_name = server if isinstance(server, str) else None
        metadata_suffix = ""
        if capability_resolver is not None and server_name:
            lookup = capability_resolver.lookup_cached(server_name, raw_id, command)
            if (
                lookup.status is CapabilityLookupStatus.FOUND
                and lookup.metadata is not None
            ):
                metadata_suffix = f" ({lookup.metadata.format_summary()})"
        return Classification(
            Risk.RISKY,
            f"It queues capability {command!r} on agent '{raw_id}'"
            f"{server_phrase(server_name)}{metadata_suffix}.",
        )

    return _classify_task_agent


async def _wait_via_events(
    *,
    servers: Servers,
    server: str,
    task_id: str,
    deadline: float,
    fetch_task: Callable[[float], Awaitable[TaskModel]],
    format_task: Callable[..., str],
    last_task: list[TaskModel],
) -> str | None:
    """Wait for a task via the session's shared events stream, or return None to fall back.

    Attaches a local listener before doing the initial REST fetch so a completion
    arriving in between cannot be missed. Every network operation is bounded by
    `deadline`, and a slow safety poll guards against dropped events. Returns `None`
    when the events stream cannot be connected or drops mid-wait, letting the caller
    fall back to REST polling for any remaining time.
    """
    loop = asyncio.get_running_loop()
    remaining = deadline - loop.time()
    if remaining <= 0:
        return None

    # Cap WS setup to half the remaining budget so a hung WS handshake/subscribe
    # still leaves time to fetch the task state over REST before the deadline.
    try:
        stream = await servers.session(name=server).task_events_stream(
            timeout=remaining * 0.5
        )
    except WebsocketsAPIError:
        return None

    woke = asyncio.Event()
    known_agent_id: str | None = None
    seen_removed_agents: set[str] = set()

    def _on_event(msg: EventMessageModel) -> None:
        if not isinstance(msg.data, Mapping):
            return
        if msg.event_type is EventType.AGENT_TASK_COMPLETED:
            task_data = msg.data.get("task")
            if (
                isinstance(task_data, Mapping)
                and str(task_data.get("task_id")) == task_id
            ):
                woke.set()
        elif msg.event_type is EventType.TASK_DELETED:
            if str(msg.data.get("task_id")) == task_id:
                woke.set()
        elif msg.event_type in (
            EventType.AGENT_DELETED,
            EventType.AGENT_DEREGISTERED,
        ):
            aid = msg.data.get("agent_id")
            if isinstance(aid, str):
                seen_removed_agents.add(aid)
                if known_agent_id is not None and aid == known_agent_id:
                    woke.set()

    stream.add_listener(_on_event)
    try:
        remaining = deadline - loop.time()
        if remaining <= 0:
            return None
        task = await fetch_task(remaining)
        last_task[:] = [task]
        if task.status.state in _TERMINAL_TASK_STATES:
            return format_task(task, timed_out=False)
        known_agent_id = str(task.agent_id)
        if known_agent_id in seen_removed_agents:
            woke.set()

        while True:
            if not woke.is_set():
                remaining = deadline - loop.time()
                if remaining <= 0:
                    return format_task(task, timed_out=True)

                wait_slice = min(remaining, _SAFETY_POLL_INTERVAL_SECONDS)
                woke_task = asyncio.create_task(woke.wait())
                disc_task = asyncio.create_task(stream.wait_until_disconnected())
                try:
                    done, pending = await asyncio.wait(
                        (woke_task, disc_task),
                        timeout=wait_slice,
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                    for pending_task in pending:
                        pending_task.cancel()
                    await asyncio.gather(*pending, return_exceptions=True)
                    if disc_task in done:
                        with contextlib.suppress(WebsocketsAPIError):
                            disc_task.result()
                except BaseException:
                    for pending_task in (woke_task, disc_task):
                        if not pending_task.done():
                            pending_task.cancel()
                    await asyncio.gather(woke_task, disc_task, return_exceptions=True)
                    raise

                if woke_task not in done:
                    if disc_task in done:
                        # Socket dropped or closed mid-wait; fall back to REST polling.
                        return None
                    # Either the safety-poll slice or the overall deadline elapsed.
                    remaining = deadline - loop.time()
                    if remaining <= 0:
                        return format_task(task, timed_out=True)
                    task = await fetch_task(remaining)
                    last_task[:] = [task]
                    if task.status.state in _TERMINAL_TASK_STATES:
                        return format_task(task, timed_out=False)
                    continue

            woke.clear()
            remaining = deadline - loop.time()
            if remaining <= 0:
                return format_task(task, timed_out=True)
            task = await fetch_task(remaining)
            last_task[:] = [task]
            if task.status.state in _TERMINAL_TASK_STATES:
                return format_task(task, timed_out=False)
    finally:
        # Purely local deregistration: cannot hang or disturb other waiters.
        stream.remove_listener(_on_event)


def build_agent_tools(
    servers: Servers,
    *,
    capability_resolver: CapabilityResolver | None = None,
) -> list[BaseTool]:
    """Return tools for inspecting, managing, and tasking agents and their tasks."""

    @risk(Risk.SAFE)
    @tool
    async def list_agents(server: ServerArgument) -> str:
        """List all agents registered with the Consortium server (compact summaries)."""

        async def _op(rest_api: RestAPI) -> list[dict[str, Any]]:
            agents = await rest_api.get_all_agents()
            if capability_resolver is not None:
                for agent in agents:
                    capability_resolver.prime_from_agent(server=server, agent=agent)
            return [summarize_agent(agent=agent) for agent in agents]

        return await run_api(servers=servers, server=server, operation=_op)

    @risk(
        classify_id_call(
            "agent_id",
            Risk.SAFE,
            lambda s, aid: f"It reads agent '{aid}'{server_phrase(s)}.",
        )
    )
    @tool
    async def get_agent(server: ServerArgument, agent_id: str) -> str:
        """Return full details for one agent, including capabilities and agent data."""

        async def _op(rest_api: RestAPI) -> dict[str, Any]:
            agent = await rest_api.get_agent_by_agent_id(agent_id=agent_id)
            if capability_resolver is not None:
                capability_resolver.prime_from_agent(
                    server=server, agent=agent, expected_agent_id=agent_id
                )
            return agent.model_dump(mode="json")

        return await run_api(
            servers=servers,
            server=server,
            operation=_op,
            uuids={"agent_id": agent_id},
        )

    @risk(
        classify_id_call(
            "agent_id",
            Risk.RISKY,
            lambda s, aid: f"It updates agent '{aid}'{server_phrase(s)}.",
        )
    )
    @tool
    async def update_agent(
        server: ServerArgument,
        agent_id: str,
        name: str | None = None,
        description: str | None = None,
    ) -> str:
        """Update the name or description of a registered agent."""
        body = build_patch_payload(name=name, description=description)
        if not body:
            return error_json(
                "Provide at least one of 'name' or 'description' to update."
            )

        async def _op(rest_api: RestAPI) -> dict[str, Any]:
            agent = await rest_api.update_agent_by_agent_id(
                agent_id=agent_id,
                new_agent_attributes=body,
            )
            return agent.model_dump(mode="json")

        return await run_api(
            servers=servers,
            server=server,
            operation=_op,
            uuids={"agent_id": agent_id},
        )

    @risk(
        classify_id_call(
            "agent_id",
            Risk.RISKY,
            lambda s, aid: (
                f"It permanently removes agent '{aid}'{server_phrase(s)} and marks "
                "its queued or running tasks errored."
            ),
        )
    )
    @tool
    async def delete_agent(server: ServerArgument, agent_id: str) -> str:
        """Remove an agent from the server (marks any queued or running tasks errored)."""

        async def _op(rest_api: RestAPI) -> dict[str, Any]:
            await rest_api.delete_agent_by_agent_id(agent_id=agent_id)
            return {"deleted": True, "agent_id": agent_id}

        return await run_api(
            servers=servers,
            server=server,
            operation=_op,
            uuids={"agent_id": agent_id},
        )

    @risk(
        classify_id_call(
            "agent_id",
            Risk.SAFE,
            lambda s, aid: f"It lists agent tasks{server_phrase(s)}.",
            optional=True,
        )
    )
    @tool
    async def list_agent_tasks(
        server: ServerArgument,
        agent_id: str | None = None,
        status: TaskStatusFilter | None = None,
    ) -> str:
        """List agent tasks (compact summaries), optionally filtered by agent_id or status."""

        async def _op(rest_api: RestAPI) -> list[dict[str, Any]]:
            tasks = await rest_api.get_all_agent_tasks(
                agent_id=agent_id,
                status=status,
            )
            return [summarize_task(task=task) for task in tasks]

        return await run_api(
            servers=servers,
            server=server,
            operation=_op,
            uuids={"agent_id": agent_id},
        )

    @risk(
        classify_id_call(
            "task_id",
            Risk.SAFE,
            lambda s, tid: f"It reads task '{tid}'{server_phrase(s)}.",
        )
    )
    @tool
    async def get_task(
        server: ServerArgument,
        task_id: str,
        limit: EventLogLimit = None,
        offset: EventLogOffset = None,
    ) -> str:
        """Return full details and the most recent event log entries for one task."""

        async def _op(rest_api: RestAPI) -> dict[str, Any]:
            task = await rest_api.get_agent_task_by_task_id(
                task_id=task_id,
                limit=limit,
                offset=offset,
            )
            return task.model_dump(mode="json")

        return await run_api(
            servers=servers,
            server=server,
            operation=_op,
            uuids={"task_id": task_id},
        )

    @risk(_build_classify_task_agent(capability_resolver))
    @tool
    async def task_agent(
        server: ServerArgument,
        agent_id: str,
        command: Annotated[
            str,
            Field(
                min_length=1,
                description=(
                    "Capability command name declared by the agent's type. "
                    "Call get_agent first to inspect available capabilities and options."
                ),
            ),
        ],
        arguments: Annotated[
            dict[str, Any] | None,
            Field(
                description=(
                    "Command option values keyed by option name. Omitted optional "
                    "options take their declared defaults."
                )
            ),
        ] = None,
    ) -> str:
        """Queue a capability command as a task on a registered agent.

        Returns the queued task immediately; call wait_for_task (or get_task) to
        retrieve its output once the agent executes it.
        """
        if not command.strip():
            return error_json("'command' must be a non-empty string.")

        async def _op(rest_api: RestAPI) -> dict[str, Any]:
            task = await rest_api.task_agent_by_agent_id(
                agent_id=agent_id,
                command=command,
                arguments=arguments or {},
            )
            return task.model_dump(mode="json")

        return await run_api(
            servers=servers,
            server=server,
            operation=_op,
            uuids={"agent_id": agent_id},
        )

    @risk(
        classify_id_call(
            "task_id",
            Risk.SAFE,
            lambda s, tid: f"It waits for task '{tid}'{server_phrase(s)} to finish.",
        )
    )
    @tool
    async def wait_for_task(
        server: ServerArgument,
        task_id: str,
        timeout_seconds: Annotated[
            float,
            Field(
                ge=0,
                le=_MAX_WAIT_SECONDS,
                description=(
                    "Maximum seconds to wait for the task to reach a terminal state "
                    "(SUCCEEDED, FAILED, ERRORED, or CANCELLED), up to 300 "
                    "seconds."
                ),
            ),
        ] = _DEFAULT_WAIT_SECONDS,
        limit: EventLogLimit = None,
        offset: EventLogOffset = None,
    ) -> str:
        """Wait for a task to finish or until timeout_seconds elapses.

        Uses the server's events WebSocket when available so completion wakes up
        immediately without polling, falling back to periodic polling if the
        events stream is unavailable or drops mid-wait. Returns the latest task
        details and event log page with a top-level `timed_out` boolean indicating
        whether the task was still QUEUED or RUNNING when the timeout expired.
        """
        if not is_valid_uuid(task_id):
            return error_json("'task_id' must be a valid UUID.")
        if not math.isfinite(timeout_seconds) or not (
            0 <= timeout_seconds <= _MAX_WAIT_SECONDS
        ):
            return error_json(
                f"'timeout_seconds' must be between 0 and {int(_MAX_WAIT_SECONDS)}."
            )

        async def _fetch_task(timeout: float | None = None) -> TaskModel:
            async def _get() -> TaskModel:
                async with servers.session(name=server).rest_api() as rest_api:
                    return await rest_api.get_agent_task_by_task_id(
                        task_id=task_id,
                        limit=limit,
                        offset=offset,
                    )

            if timeout is None:
                return await _get()
            async with asyncio.timeout(max(timeout, 0.0)):
                return await _get()

        def _format_task(task: TaskModel, *, timed_out: bool) -> str:
            # First, as a long result is cut at the end.
            return format_result(
                {"timed_out": timed_out, **task.model_dump(mode="json")}
            )

        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout_seconds
        last_task: list[TaskModel] = []

        try:
            if timeout_seconds == 0:
                task = await _fetch_task(_ZERO_WAIT_FETCH_TIMEOUT_SECONDS)
                return _format_task(
                    task,
                    timed_out=task.status.state not in _TERMINAL_TASK_STATES,
                )

            ws_result = await _wait_via_events(
                servers=servers,
                server=server,
                task_id=task_id,
                deadline=deadline,
                fetch_task=_fetch_task,
                format_task=_format_task,
                last_task=last_task,
            )
            if ws_result is not None:
                return ws_result

            # Events websocket unavailable or dropped mid-wait: poll over REST until
            # terminal state or deadline.
            while True:
                remaining = deadline - loop.time()
                if remaining <= 0:
                    if last_task:
                        return _format_task(last_task[0], timed_out=True)
                    return error_json(
                        f"Timed out waiting for task '{task_id}' after "
                        f"{timeout_seconds:g} seconds."
                    )
                task = await _fetch_task(remaining)
                last_task[:] = [task]
                if task.status.state in _TERMINAL_TASK_STATES:
                    return _format_task(task, timed_out=False)

                remaining = deadline - loop.time()
                if remaining <= 0:
                    return _format_task(task, timed_out=True)
                await asyncio.sleep(min(_POLL_INTERVAL_SECONDS, remaining))
        except TimeoutError:
            if last_task:
                return _format_task(last_task[0], timed_out=True)
            return error_json(
                f"Timed out waiting for task '{task_id}' after "
                f"{timeout_seconds:g} seconds."
            )
        except RestAPIOperationError as exc:
            return format_operation_error(exc)
        except (ConsortiumAPIError, HarnessError) as exc:
            return error_json(message=str(exc))

    @risk(
        classify_id_call(
            "task_id",
            Risk.RISKY,
            lambda s, tid: f"It permanently deletes task '{tid}'{server_phrase(s)}.",
        )
    )
    @tool
    async def delete_task(server: ServerArgument, task_id: str) -> str:
        """Delete a task from the server (fails if the task is currently RUNNING)."""

        async def _op(rest_api: RestAPI) -> dict[str, Any]:
            await rest_api.delete_task_by_task_id(task_id=task_id)
            return {"deleted": True, "task_id": task_id}

        return await run_api(
            servers=servers,
            server=server,
            operation=_op,
            uuids={"task_id": task_id},
        )

    return [
        list_agents,
        get_agent,
        update_agent,
        delete_agent,
        task_agent,
        list_agent_tasks,
        get_task,
        wait_for_task,
        delete_task,
    ]
