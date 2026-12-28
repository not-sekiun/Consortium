from enum import StrEnum, unique


class State(StrEnum):
    """Lifecycle state of a listener, generator or individual build step."""

    INITIALIZED = "INITIALIZED"
    STARTED = "STARTED"
    RUNNING = "RUNNING"
    STOPPING = "STOPPING"
    COMPLETED = "COMPLETED"
    STOPPED = "STOPPED"
    CANCELLED = "CANCELLED"
    ERRORED = "ERRORED"
    FATAL = "FATAL"


class OptionType(StrEnum):
    """Identifies which option definition an `OptionModel` contains."""

    SINGLE_VALUE_OPTION = "SINGLE_VALUE_OPTION"
    """One string, integer, float or boolean."""

    LIST_VALUE_OPTION = "LIST_VALUE_OPTION"
    """A list of primitive values, optionally restricted to one type."""

    CHOICE_VALUE_OPTION = "CHOICE_VALUE_OPTION"
    """One value from a predefined set."""

    TOGGLEABLE_CHOICES_VALUE_OPTION = "TOGGLEABLE_CHOICES_VALUE_OPTION"
    """A boolean setting for each named choice."""

    DICTIONARY_VALUE_OPTION = "DICTIONARY_VALUE_OPTION"
    """A mapping from string keys to primitive values."""


@unique
class UserPermissions(StrEnum):
    """Permissions a role can grant for REST operations and the events WebSocket."""

    ALL = "ALL"
    """Every permission, including those that later releases add."""

    # Permissions for the /api/logout endpoint
    LOGOUT_USER_ACCOUNT_BY_USER_ACCOUNT_ID = "LOGOUT_USER_ACCOUNT_BY_USER_ACCOUNT_ID"
    LOGOUT_USER_BY_USER_ID = "LOGOUT_USER_BY_USER_ID"

    # Permissions for the /api/user-accounts endpoint
    CREATE_USER_ACCOUNT = "CREATE_USER_ACCOUNT"
    READ_USER_ACCOUNT_BY_USER_ACCOUNT_ID = "READ_USER_ACCOUNT_BY_USER_ACCOUNT_ID"
    READ_ALL_USER_ACCOUNTS = "READ_ALL_USER_ACCOUNTS"
    READ_OWN_USER_ACCOUNT = "READ_OWN_USER_ACCOUNT"
    UPDATE_OWN_USER_ACCOUNT = "UPDATE_OWN_USER_ACCOUNT"
    UPDATE_USER_ACCOUNT_BY_USER_ACCOUNT_ID = "UPDATE_USER_ACCOUNT_BY_USER_ACCOUNT_ID"
    DELETE_USER_ACCOUNT_BY_USER_ACCOUNT_ID = "DELETE_USER_ACCOUNT_BY_USER_ACCOUNT_ID"

    # Permissions for the /api/roles endpoint
    CREATE_ROLE = "CREATE_ROLE"
    READ_ALL_ROLES = "READ_ALL_ROLES"
    READ_ROLE_BY_ROLE_ID = "READ_ROLE_BY_ROLE_ID"
    UPDATE_ROLE_BY_ROLE_ID = "UPDATE_ROLE_BY_ROLE_ID"
    DELETE_ROLE_BY_ROLE_ID = "DELETE_ROLE_BY_ROLE_ID"

    # Permissions for the /api/users endpoint
    READ_OWN_USER = "READ_OWN_USER"
    READ_ALL_USERS = "READ_ALL_USERS"
    READ_USER_BY_USER_ID = "READ_USER_BY_USER_ID"
    UPDATE_OWN_USER = "UPDATE_OWN_USER"
    UPDATE_USER_BY_USER_ID = "UPDATE_USER_BY_USER_ID"

    # Permissions for the /api/server endpoint
    READ_SERVER_RELEASE = "READ_SERVER_RELEASE"
    READ_SERVER_CONFIG = "READ_SERVER_CONFIG"

    # Permissions for the /api/listener-templates endpoint
    CREATE_LISTENER = "CREATE_LISTENER"
    READ_ALL_LISTENER_TEMPLATES = "READ_ALL_LISTENER_TEMPLATES"
    READ_LISTENER_TEMPLATE_BY_LISTENER_TEMPLATE_ID = (
        "READ_LISTENER_TEMPLATE_BY_LISTENER_TEMPLATE_ID"
    )

    # Permissions for the /api/listeners endpoint
    READ_ALL_LISTENERS = "READ_ALL_LISTENERS"
    READ_LISTENER_BY_LISTENER_ID = "READ_LISTENER_BY_LISTENER_ID"
    START_LISTENER_BY_LISTENER_ID = "START_LISTENER_BY_LISTENER_ID"
    STOP_LISTENER_BY_LISTENER_ID = "STOP_LISTENER_BY_LISTENER_ID"
    CANCEL_LISTENER_BY_LISTENER_ID = "CANCEL_LISTENER_BY_LISTENER_ID"
    UPDATE_LISTENER_BY_LISTENER_ID = "UPDATE_LISTENER_BY_LISTENER_ID"
    DELETE_LISTENER_BY_LISTENER_ID = "DELETE_LISTENER_BY_LISTENER_ID"

    # Permissions for the /api/agent-templates endpoint
    CREATE_AGENT_GENERATOR = "CREATE_AGENT_GENERATOR"
    READ_ALL_AGENT_TEMPLATES = "READ_ALL_AGENT_TEMPLATES"
    READ_AGENT_TEMPLATE_BY_AGENT_TEMPLATE_ID = (
        "READ_AGENT_TEMPLATE_BY_AGENT_TEMPLATE_ID"
    )

    # Permissions for the /api/agent-generators endpoint
    READ_ALL_AGENT_GENERATORS = "READ_ALL_AGENT_GENERATORS"
    READ_AGENT_GENERATOR_BY_AGENT_GENERATOR_ID = (
        "READ_AGENT_GENERATOR_BY_AGENT_GENERATOR_ID"
    )
    START_AGENT_GENERATOR_BY_AGENT_GENERATOR_ID = (
        "START_AGENT_GENERATOR_BY_AGENT_GENERATOR_ID"
    )
    STOP_AGENT_GENERATOR_BY_AGENT_GENERATOR_ID = (
        "STOP_AGENT_GENERATOR_BY_AGENT_GENERATOR_ID"
    )
    CANCEL_AGENT_GENERATOR_BY_AGENT_GENERATOR_ID = (
        "CANCEL_AGENT_GENERATOR_BY_AGENT_GENERATOR_ID"
    )
    UPDATE_AGENT_GENERATOR_BY_AGENT_GENERATOR_ID = (
        "UPDATE_AGENT_GENERATOR_BY_AGENT_GENERATOR_ID"
    )
    DELETE_AGENT_GENERATOR_BY_AGENT_GENERATOR_ID = (
        "DELETE_AGENT_GENERATOR_BY_AGENT_GENERATOR_ID"
    )

    # Permissions for the /api/remote-providers endpoint
    READ_ALL_REMOTE_PROVIDERS = "READ_ALL_REMOTE_PROVIDERS"
    READ_REMOTE_PROVIDER_BY_PROVIDER_ID = "READ_REMOTE_PROVIDER_BY_PROVIDER_ID"

    # Permissions for the /api/agents endpoint
    READ_ALL_AGENTS = "READ_ALL_AGENTS"
    READ_AGENT_BY_AGENT_ID = "READ_AGENT_BY_AGENT_ID"

    READ_ALL_AGENT_TASKS = "READ_ALL_AGENT_TASKS"
    READ_AGENT_TASK_BY_TASK_ID = "READ_AGENT_TASK_BY_TASK_ID"

    TASK_AGENT_BY_AGENT_ID = "TASK_AGENT_BY_AGENT_ID"
    UPDATE_AGENT_BY_AGENT_ID = "UPDATE_AGENT_BY_AGENT_ID"
    DELETE_AGENT_BY_AGENT_ID = "DELETE_AGENT_BY_AGENT_ID"
    CANCEL_AGENT_TASK_BY_TASK_ID = "CANCEL_AGENT_TASK_BY_TASK_ID"
    DELETE_AGENT_TASK_BY_TASK_ID = "DELETE_AGENT_TASK_BY_TASK_ID"

    # Permissions for the /api/ws/events endpoint
    USE_EVENTS_WEBSOCKET = "USE_EVENTS_WEBSOCKET"

    # Permissions for the /api/ws/channels endpoints
    USE_CHANNELS_WEBSOCKET = "USE_CHANNELS_WEBSOCKET"

    # Permissions for the /api/assets endpoint
    UPLOAD_ASSETS = "UPLOAD_ASSETS"
    DOWNLOAD_ASSETS = "DOWNLOAD_ASSETS"
    READ_ALL_ASSETS = "READ_ALL_ASSETS"
    READ_ASSET_BY_ASSET_ID = "READ_ASSET_BY_ASSET_ID"
    UPDATE_ASSET_BY_ASSET_ID = "UPDATE_ASSET_BY_ASSET_ID"
    DELETE_ASSET_BY_ASSET_ID = "DELETE_ASSET_BY_ASSET_ID"

    # Permissions for the /api/artifacts endpoint
    DOWNLOAD_ARTIFACTS = "DOWNLOAD_ARTIFACTS"
    READ_ALL_ARTIFACTS = "READ_ALL_ARTIFACTS"
    READ_ARTIFACT_BY_ARTIFACT_ID = "READ_ARTIFACT_BY_ARTIFACT_ID"
    UPDATE_ARTIFACT_BY_ARTIFACT_ID = "UPDATE_ARTIFACT_BY_ARTIFACT_ID"
    DELETE_ARTIFACT_BY_ARTIFACT_ID = "DELETE_ARTIFACT_BY_ARTIFACT_ID"

    # Permissions for the /api/payloads endpoint
    DOWNLOAD_PAYLOADS = "DOWNLOAD_PAYLOADS"
    READ_ALL_PAYLOADS = "READ_ALL_PAYLOADS"
    READ_PAYLOAD_BY_PAYLOAD_ID = "READ_PAYLOAD_BY_PAYLOAD_ID"
    UPDATE_PAYLOAD_BY_PAYLOAD_ID = "UPDATE_PAYLOAD_BY_PAYLOAD_ID"
    DELETE_PAYLOAD_BY_PAYLOAD_ID = "DELETE_PAYLOAD_BY_PAYLOAD_ID"


class EventType(StrEnum):
    """Event identifiers shared by WebSocket subscriptions and framework event hooks.

    Attributes:
        START_SERVER: The server has started and is accepting connections.
        STOP_SERVER: The server is stopping.
        LISTENER_CREATED: A listener instance is created.
        LISTENER_ADDED: A listener is added to the server.
        LISTENER_UPDATED: A listener's configuration is updated.
        LISTENER_REMOVED: A listener is removed from the server.
        LISTENER_STARTED: A listener starts.
        LISTENER_STOPPED: A listener stops.
        LISTENER_CANCELLED: A listener is cancelled.
        LISTENER_COMPLETED: A listener finishes on its own.
        LISTENER_RUNTIME_ERRORED: A listener runtime error occurs.
        LISTENER_FATAL: A listener crashes.
        AGENT_GENERATOR_CREATED: An agent generator instance is created.
        AGENT_GENERATOR_ADDED: An agent generator is added to the server.
        AGENT_GENERATOR_UPDATED: An agent generator's configuration is updated.
        AGENT_GENERATOR_REMOVED: An agent generator is removed from the server.
        AGENT_GENERATOR_STARTED: An agent generator starts.
        AGENT_GENERATOR_STOPPED: An agent generator stops.
        AGENT_GENERATOR_CANCELLED: An agent generator is cancelled.
        AGENT_GENERATOR_COMPLETED: An agent generator finishes its build.
        AGENT_GENERATOR_RUNTIME_ERRORED: An agent-generator runtime error occurs.
        AGENT_GENERATOR_FATAL: An agent generator crashes.
        AGENT_REGISTERED: An agent registers with the server.
        AGENT_CHECKED_IN: An agent checks in with the server.
        AGENT_UPDATED: An agent's metadata is updated.
        AGENT_DEREGISTERED: An agent deregisters from the server.
        AGENT_DELETED: An agent is deleted.
        AGENT_TASKED: A task is assigned to an agent.
        AGENT_TASK_COMPLETED: An agent completes a task.
        TASK_DELETED: A retained task record is deleted.
        CHANNEL_OPENED: A channel is opened.
        CHANNEL_DISPOSED: A channel is disposed.
        USER_LOGGED_IN: A user signs in.
        USER_LOGGED_OUT: A user signs out.
        PAYLOAD_CREATED: A payload is created.
        PAYLOAD_UPDATED: A payload is updated.
        PAYLOAD_DELETED: A payload is deleted.
        ASSET_CREATED: An asset is created.
        ASSET_UPDATED: An asset is updated.
        ASSET_DELETED: An asset is deleted.
        ARTIFACT_CREATED: An artifact is created.
        ARTIFACT_UPDATED: An artifact is updated.
        ARTIFACT_DELETED: An artifact is deleted.
    """

    START_SERVER = "START_SERVER"
    STOP_SERVER = "STOP_SERVER"

    LISTENER_CREATED = "LISTENER_CREATED"
    LISTENER_ADDED = "LISTENER_ADDED"
    LISTENER_UPDATED = "LISTENER_UPDATED"
    LISTENER_REMOVED = "LISTENER_REMOVED"
    LISTENER_STARTED = "LISTENER_STARTED"
    LISTENER_STOPPED = "LISTENER_STOPPED"
    LISTENER_CANCELLED = "LISTENER_CANCELLED"
    LISTENER_COMPLETED = "LISTENER_COMPLETED"
    LISTENER_RUNTIME_ERRORED = "LISTENER_RUNTIME_ERRORED"
    LISTENER_FATAL = "LISTENER_FATAL"

    AGENT_GENERATOR_CREATED = "AGENT_GENERATOR_CREATED"
    AGENT_GENERATOR_ADDED = "AGENT_GENERATOR_ADDED"
    AGENT_GENERATOR_UPDATED = "AGENT_GENERATOR_UPDATED"
    AGENT_GENERATOR_REMOVED = "AGENT_GENERATOR_REMOVED"
    AGENT_GENERATOR_STARTED = "AGENT_GENERATOR_STARTED"
    AGENT_GENERATOR_STOPPED = "AGENT_GENERATOR_STOPPED"
    AGENT_GENERATOR_CANCELLED = "AGENT_GENERATOR_CANCELLED"
    AGENT_GENERATOR_COMPLETED = "AGENT_GENERATOR_COMPLETED"
    AGENT_GENERATOR_RUNTIME_ERRORED = "AGENT_GENERATOR_RUNTIME_ERRORED"
    AGENT_GENERATOR_FATAL = "AGENT_GENERATOR_FATAL"

    AGENT_REGISTERED = "AGENT_REGISTERED"
    AGENT_CHECKED_IN = "AGENT_CHECKED_IN"
    AGENT_UPDATED = "AGENT_UPDATED"
    AGENT_DEREGISTERED = "AGENT_DEREGISTERED"
    AGENT_DELETED = "AGENT_DELETED"
    AGENT_TASKED = "AGENT_TASKED"
    AGENT_TASK_COMPLETED = "AGENT_TASK_COMPLETED"
    TASK_DELETED = "TASK_DELETED"

    CHANNEL_OPENED = "CHANNEL_OPENED"
    CHANNEL_DISPOSED = "CHANNEL_DISPOSED"

    USER_LOGGED_IN = "USER_LOGGED_IN"
    USER_LOGGED_OUT = "USER_LOGGED_OUT"

    PAYLOAD_CREATED = "PAYLOAD_CREATED"
    PAYLOAD_UPDATED = "PAYLOAD_UPDATED"
    PAYLOAD_DELETED = "PAYLOAD_DELETED"

    ASSET_CREATED = "ASSET_CREATED"
    ASSET_UPDATED = "ASSET_UPDATED"
    ASSET_DELETED = "ASSET_DELETED"

    ARTIFACT_CREATED = "ARTIFACT_CREATED"
    ARTIFACT_UPDATED = "ARTIFACT_UPDATED"
    ARTIFACT_DELETED = "ARTIFACT_DELETED"


class EventLogEntryType(StrEnum):
    """Category of an entry in a resource's event log."""

    SUCCESS = "SUCCESS"
    INFO = "INFO"
    FAILURE = "FAILURE"
    WARNING = "WARNING"
    ARTIFACT = "ARTIFACT"
    ERROR = "ERROR"


class TaskState(StrEnum):
    """Task lifecycle state. All but `QUEUED` and `RUNNING` are terminal."""

    QUEUED = "QUEUED"
    RUNNING = "RUNNING"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    ERRORED = "ERRORED"
    CANCELLED = "CANCELLED"


class OpSecLevel(StrEnum):
    """Expected detection footprint tiers for an agent capability.

    Attributes:
        SILENT: Pure implant-internal actions with no new host or network telemetry
            beyond normal beaconing.
        LOW: In-process native API calls that look like ordinary application behavior.
        MODERATE: Common but monitored surfaces; detectable by a tuned SOC but rarely
            alert by default.
        HIGH: Behavior that most EDRs log or flag.
        CRITICAL: High-fidelity detections that often alert immediately.
    """

    SILENT = "SILENT"
    LOW = "LOW"
    MODERATE = "MODERATE"
    HIGH = "HIGH"
    CRITICAL = "CRITICAL"


# `AgentStatus` lives here rather than alongside `Agent` in `agent_objects` because it
# is the serialized vocabulary of an agent's state, shared by the object that computes
# it and the model that exposes it. `agent_objects` pulls in the framework and task
# runtime, so defining the enum there forced anything wanting only the status vocabulary
# to drag all of that in with it.
class AgentStatus(StrEnum):
    """Agent status at the time of the response.

    `ORPHANED` means the associated listener exists but is not running.
    `UNREACHABLE` means there is no longer an associated listener.
    """

    # Capabilities are responsible for marking agents as ACTIVE or INACTIVE based on
    # whether the agent is connected or not. An agent can only be marked as ACTIVE or
    # INACTIVE for a listener that is currently running.
    ACTIVE = "ACTIVE"  # Running normally, attached to running listener
    INACTIVE = "INACTIVE"  # Agent was told explicitly to go inactive or lost connection

    # ORPHANED and UNREACHABLE are states inferred from the state of the attached
    # listener of an agent, the framework manages these states.
    ORPHANED = "ORPHANED"  # Attached listener temporarily not running but not deleted. For example, ERRORED or STOPPED
    UNREACHABLE = "UNREACHABLE"  # Attached listener was explicitly deleted, even if a new listener is created with the same parameters it will not recognize that agent


class ChannelDirection(StrEnum):
    """Which way messages travel on a channel.

    OUTPUT carries messages the server sends to the client. INPUT carries messages the
    client sends to the server. BIDIRECTIONAL carries both, on one socket.
    """

    OUTPUT = "OUTPUT"
    INPUT = "INPUT"
    BIDIRECTIONAL = "BIDIRECTIONAL"

    @property
    def has_outbound(self) -> bool:
        """Whether the server sends messages to the client in this direction."""
        return self in (ChannelDirection.OUTPUT, ChannelDirection.BIDIRECTIONAL)

    @property
    def has_inbound(self) -> bool:
        """Whether the client sends messages to the server in this direction."""
        return self in (ChannelDirection.INPUT, ChannelDirection.BIDIRECTIONAL)


class ChannelContentType(StrEnum):
    """What the messages of a channel hold, which tells a client how to show them.

    TEXT is UTF-8 text. TERMINAL is what a terminal program and its terminal send each
    other as UTF-8, control sequences included: its output, or the keys pressed. The
    messages of both are pieces to join, and one may end anywhere.
    JSON is one complete JSON value per message. BINARY is any other bytes.
    """

    TEXT = "TEXT"
    TERMINAL = "TERMINAL"
    JSON = "JSON"
    BINARY = "BINARY"


class ChannelDelivery(StrEnum):
    """How a channel behaves when its buffer is full.

    RELIABLE blocks the sender until there is space, so no message is dropped while a
    peer is attached.
    """

    RELIABLE = "RELIABLE"


class ChannelOutboundState(StrEnum):
    """The state of the direction a channel carries from the server to the client.

    OPEN accepts messages. CLOSED accepts no more, and the peer drains what is
    buffered. DRAINED is closed with nothing left to drain.
    """

    OPEN = "OPEN"
    CLOSED = "CLOSED"
    DRAINED = "DRAINED"


class ChannelInboundState(StrEnum):
    """The state of the direction a channel carries from the client to the server.

    OPEN accepts messages. CLOSED accepts no more: the client ended its direction, and
    the server drains what is buffered. RECEIVER_GONE means nothing on the server reads
    the direction any more, so buffered messages were discarded and the peer may not
    send.
    """

    OPEN = "OPEN"
    CLOSED = "CLOSED"
    RECEIVER_GONE = "RECEIVER_GONE"
