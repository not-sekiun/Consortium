import hashlib
import json
import unicodedata
import uuid
from collections.abc import Collection, Mapping, Sequence

from loguru import logger
from pydantic import JsonValue

from consortium.api.models.credential_models import CredentialSort
from consortium.api.models.enums import CredentialStatus, CredentialType, EventType
from consortium.framework._core.logger_type import LoggerType
from consortium.framework.objects.credential_objects import (
    CREDENTIAL_HOST_MAX_LENGTH,
    CREDENTIAL_ORIGIN_MAX_LENGTH,
    CREDENTIAL_REALM_MAX_LENGTH,
    CREDENTIAL_TAG_MAX_LENGTH,
    CREDENTIAL_USERNAME_MAX_LENGTH,
    Credential,
    CredentialAgentReference,
    CredentialBulkCreateResult,
    CredentialCreateResult,
    CredentialInput,
    CredentialSecret,
    CredentialSighting,
)
from consortium.framework.service_exceptions.credentials_service_exceptions import (
    CredentialNotFoundError,
    CredentialsDatabaseError,
    EmptyCredentialSecretError,
    InvalidCredentialFieldError,
)
from consortium.framework.services.credentials_service import (
    CredentialsServiceProtocol,
)
from consortium.server.database.credentials_database import (
    CredentialsDatabase,
    CredentialWrite,
)
from consortium.server.exceptions.infrastructure_exceptions.database_exceptions import (
    BaseDatabaseError,
)
from consortium.server.services.agents_service import AgentsService
from consortium.server.services.events_service import EventsService
from consortium.server.utils.background_task_utils import run_async_background_task
from consortium.server.utils.collection_utils import check_page
from consortium.server.utils.error_utils import (
    log_and_propagate_error_on_service_method,
)
from consortium.server.utils.uuid_utils import (
    normalize_uuid,
    parse_uuid,
    parse_uuids,
)


def _has_control_characters(text: str) -> bool:
    # Category "Cc" is every C0 and C1 control character, NUL and DEL included.
    return any(unicodedata.category(character) == "Cc" for character in text)


def _reject_unencodable(field_name: str, text: str) -> None:
    # An unpaired UTF-16 surrogate (category "Cs") is a valid `str` but has no UTF-8
    # encoding, so it would corrupt an identity/sighting key, crash JSON serialization of
    # the snapshot, and be rejected by PostgreSQL. Reject it at the boundary.
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        raise InvalidCredentialFieldError(
            field_name, "must be valid UTF-8 text"
        ) from None


def _clean_optional_text(
    field_name: str, value: str | None, max_length: int
) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise InvalidCredentialFieldError(field_name, "must be a string")
    stripped = value.strip()
    if not stripped:
        return None
    if _has_control_characters(stripped):
        raise InvalidCredentialFieldError(
            field_name, "must not contain control characters"
        )
    _reject_unencodable(field_name, stripped)
    if len(stripped) > max_length:
        raise InvalidCredentialFieldError(
            field_name, f"must be at most {max_length} characters"
        )
    return stripped


def _clean_origin(value: str) -> str:
    if not isinstance(value, str):
        raise InvalidCredentialFieldError("origin", "must be a string")
    stripped = value.strip()
    if _has_control_characters(stripped):
        raise InvalidCredentialFieldError(
            "origin", "must not contain control characters"
        )
    _reject_unencodable("origin", stripped)
    if len(stripped) > CREDENTIAL_ORIGIN_MAX_LENGTH:
        raise InvalidCredentialFieldError(
            "origin", f"must be at most {CREDENTIAL_ORIGIN_MAX_LENGTH} characters"
        )
    return stripped


def _clean_tags(tags: Sequence[str]) -> tuple[str, ...]:
    if isinstance(tags, (str, bytes, Mapping)):
        raise InvalidCredentialFieldError(
            "tags", "must be a sequence of strings, not a single string or mapping"
        )
    try:
        tag_list = list(tags)
    except TypeError:
        raise InvalidCredentialFieldError(
            "tags", "must be a sequence of strings"
        ) from None
    cleaned: set[str] = set()
    for tag in tag_list:
        if not isinstance(tag, str):
            raise InvalidCredentialFieldError("tags", "must be a sequence of strings")
        stripped = tag.strip()
        if not stripped:
            continue
        if _has_control_characters(stripped):
            raise InvalidCredentialFieldError(
                "tags", "must not contain control characters"
            )
        _reject_unencodable("tags", stripped)
        if len(stripped) > CREDENTIAL_TAG_MAX_LENGTH:
            raise InvalidCredentialFieldError(
                "tags", f"must each be at most {CREDENTIAL_TAG_MAX_LENGTH} characters"
            )
        cleaned.add(stripped)
    return tuple(sorted(cleaned))


def _validate_secret(secret: str) -> tuple[str, int]:
    if not isinstance(secret, str):
        raise InvalidCredentialFieldError("secret", "must be a string")
    if not secret:
        raise EmptyCredentialSecretError()
    if "\x00" in secret:
        raise InvalidCredentialFieldError("secret", "must not contain a NUL byte")
    try:
        encoded = secret.encode("utf-8")
    except UnicodeEncodeError:
        raise InvalidCredentialFieldError(
            "secret", "must be valid UTF-8 text"
        ) from None
    return hashlib.sha256(encoded).hexdigest(), len(secret)


def _validate_enum[EnumT: (CredentialType, CredentialStatus)](
    field_name: str, value: object, enum_type: type[EnumT]
) -> EnumT:
    try:
        return enum_type(value)
    except ValueError, KeyError:
        raise InvalidCredentialFieldError(
            field_name, f"is not a valid {enum_type.__name__}"
        ) from None


def _validate_write_uuid(
    field_name: str, value: str | uuid.UUID | None
) -> uuid.UUID | None:
    if value is None:
        return None
    if isinstance(value, uuid.UUID):
        return value
    try:
        return uuid.UUID(str(value))
    except ValueError, TypeError:
        raise InvalidCredentialFieldError(field_name, "is not a valid UUID") from None


# The event and the REST response put more levels around the data, and pydantic, which
# serializes both, stops at about 97 in all. This leaves them ample room.
_MAX_DATA_DEPTH = 64


# Stops at the depth it is asked about, so deep or circular data cannot exhaust the stack.
def _is_nested_deeper_than(value: object, depth: int) -> bool:
    if isinstance(value, dict):
        value = list(value.values())
    elif not isinstance(value, (list, tuple)):
        return False
    return depth == 0 or any(_is_nested_deeper_than(item, depth - 1) for item in value)


def _validate_data(
    value: Mapping[str, JsonValue] | None,
) -> dict[str, JsonValue]:
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise InvalidCredentialFieldError("credential_data", "must be a mapping")
    data = dict(value)
    if any(not isinstance(key, str) for key in data):
        raise InvalidCredentialFieldError(
            "credential_data", "must have only string keys"
        )
    if _is_nested_deeper_than(value=data, depth=_MAX_DATA_DEPTH):
        raise InvalidCredentialFieldError(
            "credential_data",
            f"must not be nested more than {_MAX_DATA_DEPTH} levels deep",
        )
    try:
        # Fail here, as a caller error, rather than at flush as a database error: reject
        # non-JSON values and NaN/Infinity, which SQLite stores but PostgreSQL refuses.
        json.dumps(data, allow_nan=False)
    except TypeError, ValueError:
        raise InvalidCredentialFieldError(
            "credential_data",
            "must be JSON-serializable without NaN or Infinity",
        ) from None
    return data


class CredentialsService(CredentialsServiceProtocol):
    def __init__(
        self,
        events_service: EventsService,
        credentials_database: CredentialsDatabase,
        agents_service: AgentsService,
    ) -> None:
        self._events_service = events_service
        self._credentials_database = credentials_database
        # Resolves a supplied agent ID into an attribution snapshot for a sighting,
        # matching how the artifacts service attributes a producing agent.
        self._agents_service = agents_service
        self._logger = logger.bind(
            logger_name=str(self), logger_type=LoggerType.SERVICE_LOGGER
        )
        self._logger.debug("Started {}", self)

    def __str__(self) -> str:
        return "Credentials Service"

    def __repr__(self) -> str:
        return "CredentialsService()"

    def _resolve_agent(
        self, agent_id: str | uuid.UUID | None
    ) -> CredentialAgentReference | None:
        if agent_id is None:
            return None
        agent = self._agents_service.get(agent_id=agent_id)
        return CredentialAgentReference(
            agent_id=uuid.UUID(str(agent.agent_id)),
            name=agent.name,
            agent_type=agent.agent_type,
        )

    def _build_write(
        self,
        secret: str,
        secret_type: CredentialType,
        username: str | None,
        realm: str | None,
        status: CredentialStatus,
        description: str,
        tags: Sequence[str],
        credential_data: Mapping[str, JsonValue] | None,
        agent_id: str | uuid.UUID | None,
        task_id: str | uuid.UUID | None,
        artifact_id: str | uuid.UUID | None,
        host: str | None,
        origin: str,
    ) -> CredentialWrite:
        secret_hash, secret_length = _validate_secret(secret)
        if not isinstance(description, str):
            raise InvalidCredentialFieldError("description", "must be a string")
        return CredentialWrite(
            realm=_clean_optional_text("realm", realm, CREDENTIAL_REALM_MAX_LENGTH),
            username=_clean_optional_text(
                "username", username, CREDENTIAL_USERNAME_MAX_LENGTH
            ),
            secret_type=_validate_enum("secret_type", secret_type, CredentialType),
            secret=secret,
            secret_hash=secret_hash,
            secret_length=secret_length,
            status=_validate_enum("status", status, CredentialStatus),
            description=description,
            tags=_clean_tags(tags),
            credential_data=_validate_data(credential_data),
            agent=self._resolve_agent(agent_id=agent_id),
            task_id=_validate_write_uuid("task_id", task_id),
            artifact_id=_validate_write_uuid("artifact_id", artifact_id),
            host=_clean_optional_text("host", host, CREDENTIAL_HOST_MAX_LENGTH),
            origin=_clean_origin(origin),
        )

    @log_and_propagate_error_on_service_method
    async def create(
        self,
        secret: str,
        secret_type: CredentialType,
        username: str | None = None,
        realm: str | None = None,
        status: CredentialStatus = CredentialStatus.UNVERIFIED,
        description: str = "",
        tags: Sequence[str] = (),
        credential_data: Mapping[str, JsonValue] | None = None,
        agent_id: str | uuid.UUID | None = None,
        task_id: str | uuid.UUID | None = None,
        artifact_id: str | uuid.UUID | None = None,
        host: str | None = None,
        origin: str = "",
    ) -> CredentialCreateResult:
        write = self._build_write(
            secret=secret,
            secret_type=secret_type,
            username=username,
            realm=realm,
            status=status,
            description=description,
            tags=tags,
            credential_data=credential_data,
            agent_id=agent_id,
            task_id=task_id,
            artifact_id=artifact_id,
            host=host,
            origin=origin,
        )
        try:
            credential, created = await self._credentials_database.upsert(write=write)
        except BaseDatabaseError as exc:
            raise CredentialsDatabaseError(
                operation="store the credential",
                underlying_error=exc.message,
            ) from exc

        event_type = (
            EventType.CREDENTIAL_CREATED if created else EventType.CREDENTIAL_UPDATED
        )
        run_async_background_task(
            coroutine=self._events_service.trigger(
                event_type=event_type,
                message=(
                    f"{'Created' if created else 'Merged'} credential: "
                    f"{credential.credential_id}"
                ),
                data=credential.to_json(),
            )
        )
        self._logger.debug(
            "{} credential {}",
            "Created" if created else "Merged into",
            credential.credential_id,
        )
        return CredentialCreateResult(credential=credential, created=created)

    @log_and_propagate_error_on_service_method
    async def create_many(
        self,
        items: Sequence[CredentialInput],
    ) -> CredentialBulkCreateResult:
        # Validate and resolve every item before opening a write transaction so an
        # invalid item fails the whole batch without changing anything.
        writes = [
            self._build_write(
                secret=item.secret,
                secret_type=item.secret_type,
                username=item.username,
                realm=item.realm,
                status=item.status,
                description=item.description,
                tags=item.tags,
                credential_data=item.credential_data,
                agent_id=item.agent_id,
                task_id=item.task_id,
                artifact_id=item.artifact_id,
                host=item.host,
                origin=item.origin,
            )
            for item in items
        ]
        if not writes:
            return CredentialBulkCreateResult(
                created_count=0, merged_count=0, credentials=()
            )

        try:
            (
                created_count,
                merged_count,
                credentials,
            ) = await self._credentials_database.upsert_many(writes=writes)
        except BaseDatabaseError as exc:
            raise CredentialsDatabaseError(
                operation="store the credentials",
                underlying_error=exc.message,
            ) from exc

        run_async_background_task(
            coroutine=self._events_service.trigger(
                event_type=EventType.CREDENTIALS_BULK_INGESTED,
                message=(
                    f"Ingested {len(credentials)} credential(s) "
                    f"({created_count} created, {merged_count} merged)"
                ),
                data={
                    "created_count": created_count,
                    "merged_count": merged_count,
                    "total_count": len(credentials),
                },
            )
        )
        self._logger.debug(
            "Ingested {} credential(s): {} created, {} merged",
            len(credentials),
            created_count,
            merged_count,
        )
        return CredentialBulkCreateResult(
            created_count=created_count,
            merged_count=merged_count,
            credentials=tuple(credentials),
        )

    @log_and_propagate_error_on_service_method
    async def get(self, credential_id: str | uuid.UUID) -> Credential:
        credential = await self.find(credential_id=credential_id)
        if credential is None:
            raise CredentialNotFoundError(
                credential_id=normalize_uuid(value=credential_id)
            )
        self._logger.debug("Retrieved credential {}", credential.credential_id)
        return credential

    @log_and_propagate_error_on_service_method
    async def find(self, credential_id: str | uuid.UUID) -> Credential | None:
        parsed_credential_id = parse_uuid(value=credential_id)
        if parsed_credential_id is None:
            return None
        try:
            return await self._credentials_database.find(
                credential_id=parsed_credential_id
            )
        except BaseDatabaseError as exc:
            raise CredentialsDatabaseError(
                operation="retrieve the credential",
                underlying_error=exc.message,
            ) from exc

    @log_and_propagate_error_on_service_method
    async def get_all(
        self,
        realm: str | None = None,
        username: str | None = None,
        secret_type: CredentialType | None = None,
        status: CredentialStatus | None = None,
        tag: str | None = None,
        secret_hash: str | None = None,
        agent_id: str | uuid.UUID | None = None,
        artifact_id: str | uuid.UUID | None = None,
        ids: Collection[str | uuid.UUID] | None = None,
        id_prefix: str | None = None,
        search: str | None = None,
        sort: CredentialSort = "datetime_first_seen",
        limit: int | None = None,
        offset: int | None = None,
    ) -> list[Credential]:
        for filter_name, filter_value in (
            ("realm", realm),
            ("username", username),
            ("tag", tag),
            ("secret_hash", secret_hash),
        ):
            if filter_value is not None:
                if not isinstance(filter_value, str):
                    raise InvalidCredentialFieldError(filter_name, "must be a string")
                if "\x00" in filter_value:
                    raise InvalidCredentialFieldError(
                        filter_name, "must not contain a NUL byte"
                    )
                _reject_unencodable(filter_name, filter_value)
        check_page(limit=limit, offset=offset)
        validated_secret_type = (
            _validate_enum("secret_type", secret_type, CredentialType)
            if secret_type is not None
            else None
        )
        validated_status = (
            _validate_enum("status", status, CredentialStatus)
            if status is not None
            else None
        )

        parsed_agent_id: uuid.UUID | None = None
        if agent_id is not None:
            parsed_agent_id = parse_uuid(value=agent_id)
            if parsed_agent_id is None:
                return []
        parsed_artifact_id: uuid.UUID | None = None
        if artifact_id is not None:
            parsed_artifact_id = parse_uuid(value=artifact_id)
            if parsed_artifact_id is None:
                return []
        parsed_ids = None if ids is None else parse_uuids(values=ids)

        try:
            credentials = await self._credentials_database.get_all(
                realm=realm,
                username=username,
                secret_type=validated_secret_type,
                status=validated_status,
                tag=tag,
                secret_hash=secret_hash,
                agent_id=parsed_agent_id,
                artifact_id=parsed_artifact_id,
                ids=parsed_ids,
                id_prefix=id_prefix,
                search=search,
                sort=sort,
                limit=limit,
                offset=offset,
            )
        except BaseDatabaseError as exc:
            raise CredentialsDatabaseError(
                operation="retrieve credentials",
                underlying_error=exc.message,
            ) from exc
        self._logger.debug("Retrieved {} credential(s)", len(credentials))
        return credentials

    @log_and_propagate_error_on_service_method
    async def get_secret(self, credential_id: str | uuid.UUID) -> CredentialSecret:
        parsed_credential_id = parse_uuid(value=credential_id)
        secret: CredentialSecret | None = None
        if parsed_credential_id is not None:
            try:
                secret = await self._credentials_database.find_secret(
                    credential_id=parsed_credential_id
                )
            except BaseDatabaseError as exc:
                raise CredentialsDatabaseError(
                    operation="retrieve the credential secret",
                    underlying_error=exc.message,
                ) from exc
        if secret is None:
            raise CredentialNotFoundError(
                credential_id=normalize_uuid(value=credential_id)
            )
        self._logger.debug("Retrieved secret for credential {}", secret.credential_id)
        return secret

    @log_and_propagate_error_on_service_method
    async def get_sightings(
        self,
        credential_id: str | uuid.UUID,
    ) -> list[CredentialSighting]:
        parsed_credential_id = parse_uuid(value=credential_id)
        sightings: list[CredentialSighting] | None = None
        if parsed_credential_id is not None:
            try:
                sightings = await self._credentials_database.get_sightings(
                    credential_id=parsed_credential_id
                )
            except BaseDatabaseError as exc:
                raise CredentialsDatabaseError(
                    operation="retrieve the credential sightings",
                    underlying_error=exc.message,
                ) from exc
        if sightings is None:
            raise CredentialNotFoundError(
                credential_id=normalize_uuid(value=credential_id)
            )
        self._logger.debug(
            "Retrieved {} sighting(s) for credential {}",
            len(sightings),
            parsed_credential_id,
        )
        return sightings

    @log_and_propagate_error_on_service_method
    async def update(
        self,
        credential_id: str | uuid.UUID,
        status: CredentialStatus | None = None,
        description: str | None = None,
        tags: Sequence[str] | None = None,
        credential_data: Mapping[str, JsonValue] | None = None,
    ) -> Credential:
        validated_status = (
            _validate_enum("status", status, CredentialStatus)
            if status is not None
            else None
        )
        if description is not None and not isinstance(description, str):
            raise InvalidCredentialFieldError("description", "must be a string")
        validated_tags = _clean_tags(tags) if tags is not None else None
        validated_data = (
            _validate_data(credential_data) if credential_data is not None else None
        )

        parsed_credential_id = parse_uuid(value=credential_id)
        if parsed_credential_id is None:
            raise CredentialNotFoundError(
                credential_id=normalize_uuid(value=credential_id)
            )

        try:
            credential, changed = await self._credentials_database.update(
                credential_id=parsed_credential_id,
                status=validated_status,
                description=description,
                tags=validated_tags,
                credential_data=validated_data,
            )
        except BaseDatabaseError as exc:
            raise CredentialsDatabaseError(
                operation="update the credential",
                underlying_error=exc.message,
            ) from exc
        if credential is None:
            raise CredentialNotFoundError(
                credential_id=normalize_uuid(value=credential_id)
            )

        if changed:
            run_async_background_task(
                coroutine=self._events_service.trigger(
                    event_type=EventType.CREDENTIAL_UPDATED,
                    message=f"Updated credential: {credential.credential_id}",
                    data=credential.to_json(),
                )
            )
            self._logger.debug("Updated credential {}", credential.credential_id)
        return credential

    @log_and_propagate_error_on_service_method
    async def delete(self, credential_id: str | uuid.UUID) -> None:
        parsed_credential_id = parse_uuid(value=credential_id)
        deleted: Credential | None = None
        if parsed_credential_id is not None:
            try:
                deleted = await self._credentials_database.delete(
                    credential_id=parsed_credential_id
                )
            except BaseDatabaseError as exc:
                raise CredentialsDatabaseError(
                    operation="delete the credential",
                    underlying_error=exc.message,
                ) from exc
        if deleted is None:
            raise CredentialNotFoundError(
                credential_id=normalize_uuid(value=credential_id)
            )

        run_async_background_task(
            coroutine=self._events_service.trigger(
                event_type=EventType.CREDENTIAL_DELETED,
                message=f"Deleted credential: {deleted.credential_id}",
                data=deleted.to_json(),
            )
        )
        self._logger.debug("Deleted credential {}", deleted.credential_id)
