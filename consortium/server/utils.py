import asyncio
import contextlib
import functools
import inspect
import ipaddress
import json
import operator
import os
import pathlib
import random
import shutil
import socket
import stat
import uuid
from collections.abc import (
    Callable,
    Coroutine,
    Set as AbstractSet,
)
from typing import TYPE_CHECKING, Any

import jwt
from fastapi.security.utils import get_authorization_scheme_param
from loguru import logger
from pydantic import BaseModel, RootModel, ValidationError, create_model

from consortium.framework._core.utils import _format_validation_error_location
from consortium.framework.framework_exceptions.base_framework_exception import (
    BaseFrameworkError,
)
from consortium.framework.utils.shell_utils import run_command
from consortium.server.exceptions.object_exceptions.base_object_exception import (
    BaseObjectError,
)
from consortium.server.exceptions.service_exceptions.base_service_exception import (
    BaseServiceError,
)
from consortium.server.exceptions.service_exceptions.users_service_exceptions import (
    UserAccessTokenNotFoundError,
)
from consortium.server.models.logging_models import LoggerType
from consortium.server.server_jwt_config import (
    JSON_WEB_TOKEN_ALGORITHMS,
    JSON_WEB_TOKEN_SECRET_KEY,
)

if TYPE_CHECKING:
    from fastapi.requests import HTTPConnection
    from fastapi.routing import APIRoute
    from loguru import Logger

    from consortium.server.exceptions.api_exceptions.base_api_exception import (
        BaseAPIError,
    )
    from consortium.server.objects.user_objects import User
    from consortium.server.services.users_service import UsersService


def format_validation_error(exc: ValidationError) -> str:
    # Pydantic's default `str(exc)` renders every error as a multi line block that
    # repeats the model name, appends the error type in brackets and tacks on a
    # documentation URL, which is noisy when all a caller wants to surface is what went
    # wrong and where. This collapses each error into a single readable line of the form
    # `<location>: <message> (type=<error type>)` and joins them, so callers can print
    # `format_validation_error(exc)` in place of a bare `exc`.
    #
    # The location is rendered with the same field path formatting the framework uses for
    # its own validation errors (`options[0].name` rather than the raw `('options', 0,
    # 'name')` tuple), so both surfaces read consistently. When an error has no location
    # (for example a model level validator failure) the location is reported as the
    # placeholder `(model)` rather than an empty string.
    errors = exc.errors()
    if not errors:
        return "No validation errors were reported."

    formatted_errors = []
    for error in errors:
        location = _format_validation_error_location(location=error["loc"]) or "(model)"
        formatted_errors.append(f"{location}: {error['msg']} (type={error['type']})")

    error_count = len(formatted_errors)
    header = f"{error_count} validation error{'s' if error_count != 1 else ''}:"
    return "\n".join([header, *(f"  - {line}" for line in formatted_errors)])


FILESYSTEM_ERRORS: tuple[type[Exception], ...] = (OSError,)


@contextlib.contextmanager
def wrap_filesystem_errors(
    error_type: Callable[..., Exception],
    operation: str,
    path: pathlib.Path | str,
):
    # Converts a raw filesystem exception into whichever typed domain error the calling
    # module reports its own failures through. `error_type` is injected rather than fixed
    # because the same wrapping is wanted from both the service layer
    # (`ConsortiumDirectoryFileSystemError`) and the object
    # layer (`RepositoryResourceFileSystemError`), which sit in separate exception
    # hierarchies. It must accept `operation`, `path` and `underlying_error` keyword
    # arguments.
    try:
        yield
    except FILESYSTEM_ERRORS as exc:
        raise error_type(
            operation=operation,
            path=str(path),
            underlying_error=f"{type(exc).__name__}: {exc}",
        ) from exc


def atomic_write_bytes(path: pathlib.Path, data: bytes) -> int:
    # Writes to a sibling temp file, flushes and fsyncs it, then os.replace()s it over
    # the target. os.replace is atomic on the same filesystem, so an interrupted write
    # can never leave the target truncated or half-written: readers see either the old
    # file or the complete new one. A leftover ".tmp" after a crash is harmless and is
    # overwritten by the next write. Callers wrap this in their own filesystem-error
    # context so OSErrors still map to their domain error. Returns the bytes written.
    temp_path = path.with_name(path.name + ".tmp")
    with temp_path.open("wb") as temp_file:
        temp_file.write(data)
        temp_file.flush()
        os.fsync(temp_file.fileno())
    os.replace(temp_path, path)
    return len(data)


def _clear_readonly_and_retry(
    func: Callable[[str], object], path: str, exc: BaseException
) -> None:
    # Windows refuses to delete files with the read-only attribute (common in .git
    # objects). Clearing it and retrying once lets other PermissionErrors propagate.
    if not isinstance(exc, PermissionError):
        raise exc
    os.chmod(path, os.stat(path).st_mode | stat.S_IWRITE)
    func(path)


def unlink_clearing_readonly(path: pathlib.Path) -> None:
    try:
        path.unlink()
    except PermissionError as exc:
        _clear_readonly_and_retry(func=os.unlink, path=str(path), exc=exc)


def rmtree_clearing_readonly(path: pathlib.Path) -> None:
    shutil.rmtree(path, onexc=_clear_readonly_and_retry)


def use_route_name_as_operation_id(route: APIRoute) -> str:
    # FastAPI's default operationId is `{route.name}_{path}_{method}`, which makes
    # OpenAPI client generators emit long, mangled method names like
    # `get_all_agents_api_agents_all_get`. Returning just the route name yields clean
    # client methods (`get_all_agents`). This is passed to FastAPI via
    # `generate_unique_id_function`. Route names must be unique across the whole app:
    # decorator routes use their (unique) handler function name, and the repository
    # factory routes set an explicit per-router `name=` (for example "get_all_assets")
    # for exactly this reason.
    return route.name


# Cache of the union response models created by `create_union_response_model`, keyed by
# the model name. A given union (for example an invalid-UUID or unprocessable-entity 422)
# is declared on many endpoints, so caching guarantees a single class per name. Two
# distinct classes sharing a name would make the OpenAPI schema mangle both names, which
# is exactly the ugliness this helper exists to avoid.
_union_response_models: dict[str, type[BaseModel]] = {}


def create_union_response_model(
    name: str,
    exceptions: tuple[BaseAPIError, ...],
) -> type[BaseModel]:
    # Build a single named model for an error response whose body may be one of several
    # error shapes. Passing a bare union (`A | B`) as a route's response `model` leaves
    # the union anonymous, so OpenAPI client generators invent ugly names like
    # `Response404GetAgentTasksByAgentIdAndTaskId`. Wrapping the union in a named
    # RootModel gives the schema a stable component name (`name`) that generators reuse
    # verbatim, and endpoints sharing the same union share the one component.
    if name in _union_response_models:
        return _union_response_models[name]

    # `to_pydantic_model()` returns the cached, named pydantic model for each API
    # exception, so the union is over already-named components.
    error_models = tuple(exception.to_pydantic_model() for exception in exceptions)
    union_type = functools.reduce(operator.or_, error_models)
    union_response_model = create_model(name, __base__=RootModel[union_type])

    _union_response_models[name] = union_response_model
    return union_response_model


def normalize_uuid(value: str | uuid.UUID) -> str:
    return str(value)


def canonicalize_uuid(value: str | uuid.UUID) -> str | None:
    # Records keyed by a canonical lowercase UUID string need the lookup value put in
    # the same form before it is compared, so that an uppercase or braced id matches an
    # entry attached with a UUID object. Returns None when the value is not a UUID at
    # all, which callers treat as "no such record" rather than as an error. Kept
    # separate from normalize_uuid, which every service calls with identifiers that are
    # not always UUIDs and which must keep returning a str for error messages.
    try:
        return str(uuid.UUID(str(value)))
    except ValueError:
        return None


def is_domain_error(exc: BaseException) -> bool:
    # `EventsService.trigger_event` collects handler failures into an `ExceptionGroup`,
    # so the group itself is never a domain error even when every exception inside it is
    # one. Classifying by the contents keeps a group of expected event hook failures from
    # being reported as an overlooked exception. Groups can nest, so this recurses, and an
    # empty group is treated as unexpected since it carries nothing to classify.
    if isinstance(exc, BaseExceptionGroup):
        return bool(exc.exceptions) and all(
            is_domain_error(sub_exception) for sub_exception in exc.exceptions
        )
    return isinstance(exc, (BaseServiceError, BaseFrameworkError, BaseObjectError))


def log_and_propagate_error_on_service_method(func) -> Callable:
    def _log_service_method_error(
        logger: Logger, instance: Any, func_name: str, exc: Exception
    ) -> None:
        if is_domain_error(exc):
            logger.error(
                "Error in `{}.{}`. {}: {}",
                type(instance).__name__,
                func_name,
                type(exc).__name__,
                exc,
            )
        else:
            logger.opt(colors=True, exception=exc).critical(
                "<white><RED><bold>Unhandled exception in `{}.{}`. {}: {}</></></>",
                type(instance).__name__,
                func_name,
                type(exc).__name__,
                exc,
            )

    @functools.wraps(func)
    async def async_wrapper(self, *args, **kwargs):
        try:
            return await func(self, *args, **kwargs)
        except Exception as exc:
            _log_service_method_error(self._logger, self, func.__name__, exc)
            raise

    @functools.wraps(func)
    def sync_wrapper(self, *args, **kwargs):
        try:
            return func(self, *args, **kwargs)
        except Exception as exc:
            _log_service_method_error(self._logger, self, func.__name__, exc)
            raise

    if inspect.iscoroutinefunction(func):
        return async_wrapper
    else:
        return sync_wrapper


MAX_EVENT_LOG_LIMIT = 1000


# Hard server-side ceiling on how many event log entries a single request may return.
# Event logs are held in memory, so this bounds response size and memory use regardless
# of what a client asks for. Requests above this value are clamped down to it rather than
# rejected, so callers that pass a large number to mean "everything" still succeed.
def clamp_event_log_limit(limit: int) -> int:
    # Callers still validate the lower bound (gt=0) at the query layer; this only caps
    # the upper bound before the value reaches the event log.
    return min(limit, MAX_EVENT_LOG_LIMIT)


_background_tasks = set()

_background_task_logger = logger.bind(
    logger_name="Background Task", logger_type=LoggerType.SERVER_LOGGER
)


def _log_background_task_error(task: asyncio.Task) -> None:
    # Fire and forget tasks have no caller left to propagate to, so this is the only
    # place their failures can be reported. Calling `task.exception()` is also what marks
    # the exception as retrieved: without it asyncio reports the failure itself as
    # "Task exception was never retrieved", at an arbitrary later point during garbage
    # collection and outside the server's own logging.
    if task.cancelled():
        return
    exception = task.exception()
    if exception is None:
        return

    # Mirrors `log_and_propagate_error_on_service_method`: an anticipated framework error
    # is an ordinary error, anything else is an exception nobody accounted for and is
    # logged with its traceback so it can be tracked down.
    if is_domain_error(exception):
        _background_task_logger.error(
            "Error in background task `{}`. {}: {}",
            task.get_name(),
            type(exception).__name__,
            exception,
        )
    else:
        _background_task_logger.opt(colors=True, exception=exception).critical(
            "<white><RED><bold>Unhandled exception in background task `{}`. {}: {}</></></>",
            task.get_name(),
            type(exception).__name__,
            exception,
        )


# Running fire and forget background tasks safely. The _coroutine set is needed since
# tasks are only held onto by a weak reference and may be GCed at any time.
#
# `asyncio.create_task` requires a running event loop, so every caller must already be
# running inside one. Calling a service method that schedules an event from outside the
# loop raises `RuntimeError`. That is a programming error rather than a domain condition
# and no caller can act on it, so it is documented here at its origin instead of in the
# `Raises:` block of every service method that happens to emit an event.
def run_async_background_task(coroutine: Coroutine) -> None:
    # The task is named after the coroutine so a failure can be traced back to what was
    # launched, rather than to asyncio's positional `Task-<n>` default.
    task = asyncio.create_task(coroutine, name=getattr(coroutine, "__qualname__", None))
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)
    task.add_done_callback(_log_background_task_error)


async def wait_for_background_tasks(
    timeout: float,
    ignore: AbstractSet[asyncio.Task] = frozenset(),
) -> set[asyncio.Task]:
    """Waits for the scheduled background tasks to finish, including any they schedule.

    Args:
        timeout: The most seconds to wait in total.
        ignore: Tasks not to wait for.

    Returns:
        The tasks still running when the timeout ran out, which keep running. Empty if
            every task finished.
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    # The caller may itself be a background task, which cannot wait for itself.
    current_task = asyncio.current_task()
    # A task can schedule more tasks (an event handler that emits another event), so
    # look again after each wait until nothing is left.
    while pending := {
        task
        for task in _background_tasks
        if task is not current_task and task not in ignore
    }:
        remaining = deadline - loop.time()
        if remaining <= 0:
            return pending
        _, still_running = await asyncio.wait(pending, timeout=remaining)
        # With the default `ALL_COMPLETED`, tasks are left only if the timeout ran out.
        if still_running:
            return still_running
    return set()


def wrap_function_with_exception_reraising(
    func: Callable, catch_exc: Exception, reraise_exc: Exception
):
    def wrapper(*args, **kwargs):
        try:
            func(*args, **kwargs)
        except catch_exc:
            raise reraise_exc from None

    return wrapper


def generate_random_human_readable_name():
    colors = [
        "AMBER",
        "AMETHYST",
        "BERYL",
        "DIAMOND",
        "EMERALD",
        "JADE",
        "OBSIDIAN",
        "ONYX",
        "OPAL",
        "PERIDOT",
        "QUARTZ",
        "RUBY",
        "SAPPHIRE",
        "TOPAZ",
        "ZIRCON",
        "APRICOT",
        "CERISE",
        "CHERRY",
        "CORAL",
        "HEATHER",
        "INDIGO",
        "IRIS",
        "LAVENDER",
        "LILAC",
        "MARIGOLD",
        "OLIVE",
        "ORCHID",
        "PEACH",
        "ROSE",
        "SAFFRON",
        "SAGE",
        "AZURE",
        "CANARY",
        "CERULEAN",
        "CYAN",
        "FUCHSIA",
        "MAGENTA",
        "SCARLET",
        "TURQUOISE",
        "VERMILION",
        "VIOLET",
        "BRONZE",
        "COPPER",
        "GOLD",
        "IRON",
        "NICKEL",
        "PLATINUM",
        "SILVER",
        "STEEL",
        "TITANIUM",
    ]
    celestials = [
        "ALTAIR",
        "ANTARES",
        "APUS",
        "AQUILA",
        "ARA",
        "ARGO",
        "ARIES",
        "AURIGA",
        "CANCER",
        "CANIS",
        "CARINA",
        "CETUS",
        "CHARA",
        "COLUMBA",
        "CORVUS",
        "CRATER",
        "CRUX",
        "CYGNUS",
        "DELPHINUS",
        "DORADO",
        "DRACO",
        "FORNAX",
        "GEMINI",
        "GRUS",
        "HYDRA",
        "INDUS",
        "LEO",
        "LEPUS",
        "LIBRA",
        "LUPUS",
        "LYRA",
        "MENSA",
        "NORMA",
        "ORION",
        "PAVO",
        "PEGASUS",
        "PERSEUS",
        "PHOENIX",
        "PICTOR",
        "PISCES",
        "PUPPIS",
        "PYXIS",
        "SAGITTA",
        "SERPENS",
        "SIRIUS",
        "TAURUS",
        "TUCANA",
        "URSA",
        "VELA",
        "VIRGO",
    ]
    return f"{random.choice(colors).upper()} {random.choice(celestials).upper()}"


# Set on the image so the server can tell that it is running inside a container. There
# is no portable way to detect this from inside, and the checks below only make sense
# when it is true.
RUNNING_IN_DOCKER_ENVIRONMENT_VARIABLE = "RUNNING_IN_DOCKER"
_FALSE_ENVIRONMENT_VARIABLE_VALUES = frozenset({"", "0", "false", "no", "off"})


def is_running_in_docker() -> bool:
    value = os.environ.get(RUNNING_IN_DOCKER_ENVIRONMENT_VARIABLE, "")
    return value.strip().lower() not in _FALSE_ENVIRONMENT_VARIABLE_VALUES


def _is_loopback_address(host: str) -> bool:
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return host.strip().lower() == "localhost"


async def _get_own_container_host_config() -> dict[str, Any] | None:
    # A container's hostname defaults to its own short id, which is what `docker
    # inspect` needs to look itself up. This only works when a docker client and a
    # reachable engine are present, which is not guaranteed: the socket mount is
    # optional. Failing to determine the configuration is not itself a problem worth
    # reporting, so every failure path returns None and the caller stays quiet.
    output = await run_command(
        "docker",
        "inspect",
        "--format",
        "{{json .HostConfig}}",
        socket.gethostname(),
    )
    if output.return_code != 0:
        return None

    try:
        host_config = json.loads(output.stdout)
    except json.JSONDecodeError:
        return None

    return host_config if isinstance(host_config, dict) else None


def _is_port_published(host_config: dict[str, Any], local_port: int) -> bool:
    port_bindings = host_config.get("PortBindings") or {}
    for port_specification, bindings in port_bindings.items():
        # Keys are of the form "9999/tcp". A published range is expanded by the engine
        # into one key per port, so an exact match covers ranges as well.
        if port_specification.split("/")[0] == str(local_port) and bindings:
            return True
    return False


async def get_container_networking_warnings(
    local_host: str,
    local_port: int,
) -> list[str]:
    if not is_running_in_docker():
        return []

    warnings = []

    if _is_loopback_address(local_host):
        warnings.append(
            f"The server is bound to the loopback address '{local_host}' inside its "
            f"container, so it is unreachable from the host and from any other "
            f"container no matter which ports are published. Hint: set 'local_host' to "
            f"'0.0.0.0' in the server configuration file and restart the server."
        )

    host_config = await _get_own_container_host_config()
    if host_config is None:
        return warnings

    # Host networking shares the host's interfaces outright, so ports are reachable
    # without being published and there is nothing to check.
    if host_config.get("NetworkMode") == "host":
        return warnings

    if not _is_port_published(host_config, local_port):
        warnings.append(
            f"The server's port {local_port} is not published by its container, so the "
            f"REST API and the websockets events API are only reachable from inside "
            f'it. Hint: add "{local_port}:{local_port}" to the server service\'s '
            f"'ports' in docker-compose.yml, then recreate the container with "
            f"'docker compose up -d'."
        )

    return warnings


# The one place a request's JSON Web Token is turned into the session it belongs to.
# Returns None for every request that is not logged in, whatever the reason.
def get_logged_in_user(
    conn: HTTPConnection, users_service: UsersService
) -> User | None:
    scheme, encoded_json_web_token = get_authorization_scheme_param(
        authorization_header_value=conn.headers.get("authorization")
    )
    if scheme.lower() != "bearer":
        return None
    try:
        decoded_json_web_token = jwt.decode(
            jwt=encoded_json_web_token,
            key=JSON_WEB_TOKEN_SECRET_KEY,
            algorithms=JSON_WEB_TOKEN_ALGORITHMS,
            options={"require": ["sub"]},
        )
        return users_service.get_user_by_access_token(
            access_token=decoded_json_web_token["sub"]
        )
    except jwt.InvalidTokenError, UserAccessTokenNotFoundError:
        return None
