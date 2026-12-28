"""Shared helpers and summary formatters for Consortium server tools."""

import json
import re
from collections.abc import Awaitable, Callable, Mapping
from typing import Annotated, Any, Literal, TypeGuard

from pydantic import Field

from consortium.api.exceptions import ConsortiumAPIError, RestAPIOperationError
from consortium.api.models.agent_generator_models import AgentGeneratorModel
from consortium.api.models.agent_models import AgentModel
from consortium.api.models.agent_template_models import AgentTemplateModel
from consortium.api.models.listener_models import ListenerModel
from consortium.api.models.listener_template_models import ListenerTemplateModel
from consortium.api.models.repository_models import (
    ArtifactModel,
    AssetModel,
    PayloadModel,
)
from consortium.api.models.stage_models import StageModel
from consortium.api.models.task_models import TaskModel
from consortium.api.rest import RestAPI
from consortium.harness.exceptions import HarnessError
from consortium.harness.permissions.policy import Classification, Classifier, Risk
from consortium.harness.servers import Servers

# Every tool that acts on a server names it: with several connected, a default would
# let a call reach another server than the one its reviewer had in mind.
ServerArgument = Annotated[
    str, Field(description="The name of a connected server, as list_servers gives it.")
]

EventLogLimit = Annotated[
    int | None,
    Field(
        ge=1,
        le=1000,
        description=(
            "How many event log entries to return, 10 if left out. `total_count` of the "
            "event log says how many there are."
        ),
    ),
]
EventLogOffset = Annotated[
    int | None,
    Field(
        description=(
            "Position of the first event log entry to return, 0 for the oldest. A "
            "negative one counts from the end. The most recent entries if left out."
        )
    ),
]

# About 12,000 tokens: room for the details of an agent with many capabilities, but not
# for a log entry of several megabytes.
_MAX_RESULT_CHARS = 48_000

type LifecycleAction = Literal["start", "stop", "cancel"]

_LIFECYCLE_VERBS: dict[str, str] = {
    "start": "starts",
    "stop": "gracefully stops",
    "cancel": "immediately aborts",
}

# Lowercase-only canonical UUID: the server emits lowercase UUIDs, and rejecting
# uppercase hex prevents evading exact-match permission rules by changing case.
_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


# Canonical hyphenated UUID check: keeps path-traversal strings (`../`, `#`, `?`) from
# ever passing classification or reaching REST path templates.
def is_valid_uuid(value: Any) -> TypeGuard[str]:
    return isinstance(value, str) and bool(_UUID_RE.fullmatch(value))


# Build a classifier that forbids non-UUID IDs (so refusals are audited and cannot be
# loosened by permission rules) and gives reviewers a concrete description of the call.
def classify_id_call(
    id_field: str,
    level: Risk,
    describe: Callable[[str | None, str], str],
    *,
    optional: bool = False,
) -> Classifier:
    def classify(args: Mapping[str, Any]) -> Classification:
        raw_id = args.get(id_field)
        server = args.get("server")
        server_name = server if isinstance(server, str) else None
        if raw_id is None:
            if optional:
                return Classification(level, describe(server_name, ""))
            return Classification(Risk.FORBIDDEN, f"'{id_field}' must be a valid UUID.")
        if not is_valid_uuid(raw_id):
            return Classification(Risk.FORBIDDEN, f"'{id_field}' must be a valid UUID.")
        return Classification(level, describe(server_name, raw_id))

    return classify


def server_phrase(server: str | None) -> str:
    return f" on server {server!r}" if server else ""


# Classify `manage_listener` and `manage_agent_generator` calls on both the UUID and action.
def classify_lifecycle_call(id_field: str, subject: str) -> Classifier:
    def classify(args: Mapping[str, Any]) -> Classification:
        raw_id = args.get(id_field)
        if not is_valid_uuid(raw_id):
            return Classification(Risk.FORBIDDEN, f"'{id_field}' must be a valid UUID.")
        action = args.get("action")
        verb = _LIFECYCLE_VERBS.get(action) if isinstance(action, str) else None
        if verb is None:
            return Classification(
                Risk.FORBIDDEN, "'action' must be 'start', 'stop', or 'cancel'."
            )
        server = args.get("server")
        server_name = server if isinstance(server, str) else None
        return Classification(
            Risk.RISKY, f"It {verb} {subject} '{raw_id}'{server_phrase(server_name)}."
        )

    return classify


def format_result(result: Any) -> str:
    text = json.dumps(result, default=str)
    if len(text) <= _MAX_RESULT_CHARS:
        return text
    return (
        f"{text[:_MAX_RESULT_CHARS]}\n[{len(text) - _MAX_RESULT_CHARS} more characters "
        "are cut. For an event log, ask for fewer entries at a time with `limit` and "
        "`offset`.]"
    )


def format_operation_error(exc: RestAPIOperationError) -> str:
    message = exc.message
    if exc.status_code == 401 and exc.code == "UNAUTHORIZED_ERROR":
        # The session has dropped the login, and its next request makes a new one.
        message = (
            "The login to the server is no longer valid. Make the call again: it logs "
            "in by itself."
        )
    return format_result(
        {
            "error": {
                "status_code": exc.status_code,
                "code": exc.code,
                "message": message,
                "detail": exc.detail,
            }
        }
    )


async def run_api(
    servers: Servers,
    server: str,
    operation: Callable[[RestAPI], Awaitable[Any]],
    *,
    uuids: Mapping[str, str | None] | None = None,
) -> str:
    if uuids:
        for field, value in uuids.items():
            if value is not None and not is_valid_uuid(value):
                return error_json(f"'{field}' must be a valid UUID.")
    try:
        async with servers.session(name=server).rest_api() as rest_api:
            result = await operation(rest_api)
    except RestAPIOperationError as exc:
        return format_operation_error(exc)
    # Transport errors name the host and username, never the password.
    except (ConsortiumAPIError, HarnessError) as exc:
        return error_json(message=str(exc))
    return format_result(result)


def error_json(message: str) -> str:
    return format_result({"error": {"message": message}})


# Keep only explicitly supplied (`not None`) fields for a PATCH body.
def summarize_agent(agent: AgentModel) -> dict[str, Any]:
    return {
        "agent_id": agent.agent_id,
        "name": agent.name,
        "description": agent.description,
        "agent_type": agent.agent_type,
        "status": agent.status.value,
        "user": agent.user,
        "is_admin": agent.is_admin,
        "os": agent.os,
        "version": agent.version,
        "arch": agent.arch,
        "hostname": agent.hostname,
        "remote_ip": agent.remote_ip,
        "local_ip": agent.local_ip,
        "connected_listener": (
            None
            if agent.connected_listener is None
            else agent.connected_listener.model_dump(mode="json")
        ),
        "datetime_last_checked_in": agent.datetime_last_checked_in,
    }


def summarize_task(task: TaskModel) -> dict[str, Any]:
    return {
        "task_id": str(task.task_id),
        "agent_id": str(task.agent_id),
        "command": task.command,
        "arguments": task.arguments,
        "status": task.status.model_dump(mode="json"),
        "datetime_created": task.datetime_created.isoformat(),
        "datetime_started": (
            None if task.datetime_started is None else task.datetime_started.isoformat()
        ),
        "datetime_completed": (
            None
            if task.datetime_completed is None
            else task.datetime_completed.isoformat()
        ),
        "event_log_entries_count": task.event_log.total_count,
    }


def summarize_listener(listener: ListenerModel) -> dict[str, Any]:
    return {
        "listener_id": listener.listener_id,
        "name": listener.name,
        "description": listener.description,
        "endpoint": listener.endpoint,
        "listener_type": listener.listener_type,
        "status": listener.status.model_dump(mode="json"),
        "connected_agents_count": len(listener.connected_agents),
        "datetime_created": listener.datetime_created,
    }


def summarize_listener_template(template: ListenerTemplateModel) -> dict[str, Any]:
    return {
        "listener_template_id": template.listener_template_id,
        "label": template.label,
        "name": template.name,
        "description": template.description,
        "version": template.version,
        "listener_type": template.listener_type,
    }


def summarize_agent_template(template: AgentTemplateModel) -> dict[str, Any]:
    return {
        "agent_template_id": template.agent_template_id,
        "label": template.label,
        "name": template.name,
        "description": template.description,
        "version": template.version,
        "agent_type": template.agent_type,
        "compatible_listener_types": sorted(template.compatible_listener_types),
    }


def summarize_agent_generator(agent_generator: AgentGeneratorModel) -> dict[str, Any]:
    return {
        "agent_generator_id": agent_generator.agent_generator_id,
        "name": agent_generator.name,
        "description": agent_generator.description,
        "agent_type": agent_generator.agent_type,
        "compatible_listener_types": sorted(agent_generator.compatible_listener_types),
        "status": agent_generator.status.model_dump(mode="json"),
        "datetime_created": agent_generator.datetime_created,
    }


def summarize_payload(payload: PayloadModel) -> dict[str, Any]:
    return {
        "resource_id": str(payload.resource_id),
        "name": payload.name,
        "description": payload.description,
        "size": payload.size,
        "exists_on_disk": payload.exists_on_disk,
        "md5_checksum": payload.md5_checksum,
        "datetime_created": payload.datetime_created.isoformat(),
        "agent_template": payload.data.agent_template.model_dump(mode="json"),
    }


def summarize_artifact(artifact: ArtifactModel) -> dict[str, Any]:
    return {
        "resource_id": str(artifact.resource_id),
        "name": artifact.name,
        "description": artifact.description,
        "size": artifact.size,
        "exists_on_disk": artifact.exists_on_disk,
        "md5_checksum": artifact.md5_checksum,
        "datetime_created": artifact.datetime_created.isoformat(),
        "agent": (
            None
            if artifact.data.agent is None
            else artifact.data.agent.model_dump(mode="json")
        ),
    }


def summarize_asset(asset: AssetModel) -> dict[str, Any]:
    return {
        "resource_id": str(asset.resource_id),
        "name": asset.name,
        "description": asset.description,
        "size": asset.size,
        "exists_on_disk": asset.exists_on_disk,
        "md5_checksum": asset.md5_checksum,
        "datetime_created": asset.datetime_created.isoformat(),
        "user_account": (
            None
            if asset.data.user_account is None
            else asset.data.user_account.model_dump(mode="json")
        ),
    }


def summarize_stage(stage: StageModel) -> dict[str, Any]:
    return {
        "stage_id": str(stage.stage_id),
        "key": stage.key,
        "name": stage.name,
        "description": stage.description,
        "source_type": stage.source_type.value,
        "resource_id": str(stage.resource_id),
        "allowed_listener_ids": (
            None
            if stage.allowed_listener_ids is None
            else [str(listener_id) for listener_id in stage.allowed_listener_ids]
        ),
        "max_downloads": stage.max_downloads,
        "download_count": stage.download_count,
        "enabled": stage.enabled,
        "status": stage.status.value,
        "datetime_created": stage.datetime_created.isoformat(),
        "datetime_last_served": (
            None
            if stage.datetime_last_served is None
            else stage.datetime_last_served.isoformat()
        ),
    }
