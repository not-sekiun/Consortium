from enum import StrEnum, unique


class State(StrEnum):
    """Lifecycle state of a listener, agent generator or individual build step."""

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

    # Permissions for the /api/user-accounts endpoint
    CREATE_USER_ACCOUNT = "CREATE_USER_ACCOUNT"
    READ_USER_ACCOUNT = "READ_USER_ACCOUNT"
    READ_ALL_USER_ACCOUNTS = "READ_ALL_USER_ACCOUNTS"
    READ_OWN_USER_ACCOUNT = "READ_OWN_USER_ACCOUNT"
    UPDATE_OWN_USER_ACCOUNT = "UPDATE_OWN_USER_ACCOUNT"
    UPDATE_USER_ACCOUNT = "UPDATE_USER_ACCOUNT"
    DELETE_USER_ACCOUNT = "DELETE_USER_ACCOUNT"
    LOGOUT_USER_ACCOUNT = "LOGOUT_USER_ACCOUNT"

    # Permissions for the /api/roles endpoint
    CREATE_ROLE = "CREATE_ROLE"
    READ_ALL_ROLES = "READ_ALL_ROLES"
    READ_ROLE = "READ_ROLE"
    UPDATE_ROLE = "UPDATE_ROLE"
    DELETE_ROLE = "DELETE_ROLE"

    # Permissions for the /api/users endpoint
    READ_OWN_USER = "READ_OWN_USER"
    READ_ALL_USERS = "READ_ALL_USERS"
    READ_USER = "READ_USER"
    UPDATE_OWN_USER = "UPDATE_OWN_USER"
    UPDATE_USER = "UPDATE_USER"
    LOGOUT_USER = "LOGOUT_USER"

    # Permissions for the /api/server endpoint
    READ_SERVER_RELEASE = "READ_SERVER_RELEASE"
    READ_SERVER_CONFIG = "READ_SERVER_CONFIG"

    # Permissions for the /api/listener-templates endpoint
    READ_ALL_LISTENER_TEMPLATES = "READ_ALL_LISTENER_TEMPLATES"
    READ_LISTENER_TEMPLATE = "READ_LISTENER_TEMPLATE"

    # Permissions for the /api/listeners endpoint
    CREATE_LISTENER = "CREATE_LISTENER"
    READ_ALL_LISTENERS = "READ_ALL_LISTENERS"
    READ_LISTENER = "READ_LISTENER"
    START_LISTENER = "START_LISTENER"
    STOP_LISTENER = "STOP_LISTENER"
    CANCEL_LISTENER = "CANCEL_LISTENER"
    UPDATE_LISTENER = "UPDATE_LISTENER"
    DELETE_LISTENER = "DELETE_LISTENER"

    # Permissions for the /api/agent-templates endpoint
    READ_ALL_AGENT_TEMPLATES = "READ_ALL_AGENT_TEMPLATES"
    READ_AGENT_TEMPLATE = "READ_AGENT_TEMPLATE"

    # Permissions for the /api/agent-generators endpoint
    CREATE_AGENT_GENERATOR = "CREATE_AGENT_GENERATOR"
    READ_ALL_AGENT_GENERATORS = "READ_ALL_AGENT_GENERATORS"
    READ_AGENT_GENERATOR = "READ_AGENT_GENERATOR"
    START_AGENT_GENERATOR = "START_AGENT_GENERATOR"
    STOP_AGENT_GENERATOR = "STOP_AGENT_GENERATOR"
    CANCEL_AGENT_GENERATOR = "CANCEL_AGENT_GENERATOR"
    UPDATE_AGENT_GENERATOR = "UPDATE_AGENT_GENERATOR"
    DELETE_AGENT_GENERATOR = "DELETE_AGENT_GENERATOR"

    # Permissions for the /api/remote-providers endpoint
    READ_ALL_REMOTE_PROVIDERS = "READ_ALL_REMOTE_PROVIDERS"
    READ_REMOTE_PROVIDER = "READ_REMOTE_PROVIDER"

    # Permissions for the /api/agents endpoint
    READ_ALL_AGENTS = "READ_ALL_AGENTS"
    READ_AGENT = "READ_AGENT"

    READ_ALL_TASKS = "READ_ALL_TASKS"
    READ_TASK = "READ_TASK"

    TASK_AGENT = "TASK_AGENT"
    UPDATE_AGENT = "UPDATE_AGENT"
    DELETE_AGENT = "DELETE_AGENT"
    CANCEL_TASK = "CANCEL_TASK"
    DELETE_TASK = "DELETE_TASK"

    # Permissions for the /api/ws/events endpoint
    USE_EVENTS_WEBSOCKET = "USE_EVENTS_WEBSOCKET"

    # Permissions for the /api/ws/channels endpoints
    USE_CHANNELS_WEBSOCKET = "USE_CHANNELS_WEBSOCKET"

    # Permissions for the /api/assets endpoint
    UPLOAD_ASSET = "UPLOAD_ASSET"
    DOWNLOAD_ASSET = "DOWNLOAD_ASSET"
    READ_ALL_ASSETS = "READ_ALL_ASSETS"
    READ_ASSET = "READ_ASSET"
    UPDATE_ASSET = "UPDATE_ASSET"
    DELETE_ASSET = "DELETE_ASSET"

    # Permissions for the /api/artifacts endpoint
    DOWNLOAD_ARTIFACT = "DOWNLOAD_ARTIFACT"
    READ_ALL_ARTIFACTS = "READ_ALL_ARTIFACTS"
    READ_ARTIFACT = "READ_ARTIFACT"
    UPDATE_ARTIFACT = "UPDATE_ARTIFACT"
    DELETE_ARTIFACT = "DELETE_ARTIFACT"

    # Permissions for the /api/payloads endpoint
    DOWNLOAD_PAYLOAD = "DOWNLOAD_PAYLOAD"
    READ_ALL_PAYLOADS = "READ_ALL_PAYLOADS"
    READ_PAYLOAD = "READ_PAYLOAD"
    UPDATE_PAYLOAD = "UPDATE_PAYLOAD"
    DELETE_PAYLOAD = "DELETE_PAYLOAD"

    # Permissions for the /api/credentials endpoint. Reading a credential's metadata and
    # revealing its raw secret are separate permissions. The secret permission uses the
    # REVEAL_ verb, not READ_, so it is grouped under its own action and the broad `read`
    # group never grants plaintext secret access (mirroring READ_ vs DOWNLOAD_ elsewhere).
    CREATE_CREDENTIAL = "CREATE_CREDENTIAL"
    READ_ALL_CREDENTIALS = "READ_ALL_CREDENTIALS"
    READ_CREDENTIAL = "READ_CREDENTIAL"
    REVEAL_CREDENTIAL_SECRET = "REVEAL_CREDENTIAL_SECRET"
    UPDATE_CREDENTIAL = "UPDATE_CREDENTIAL"
    DELETE_CREDENTIAL = "DELETE_CREDENTIAL"

    # Permissions for the /api/stages endpoint
    CREATE_STAGE = "CREATE_STAGE"
    READ_ALL_STAGES = "READ_ALL_STAGES"
    READ_STAGE = "READ_STAGE"
    UPDATE_STAGE = "UPDATE_STAGE"
    DELETE_STAGE = "DELETE_STAGE"

    # Permissions for encryption events, as encryption keys and profiles have no endpoint
    READ_ENCRYPTION_KEY = "READ_ENCRYPTION_KEY"
    READ_ENCRYPTION_PROFILE = "READ_ENCRYPTION_PROFILE"


class EventType(StrEnum):
    """Event identifiers shared by WebSocket subscriptions and framework event hooks.

    Attributes:
        SERVER_STARTED: The server has started and is accepting connections.
        SERVER_STOPPING: The server is stopping.
        LISTENER_CREATED: A listener instance is created.
        LISTENER_UPDATED: A listener's configuration is updated.
        LISTENER_DELETED: A listener is deleted.
        LISTENER_STARTED: A listener starts.
        LISTENER_STOPPED: A listener stops.
        LISTENER_CANCELLED: A listener is cancelled.
        LISTENER_COMPLETED: A listener finishes on its own.
        LISTENER_RUNTIME_ERRORED: A listener runtime error occurs.
        LISTENER_FATAL: A listener crashes.
        AGENT_GENERATOR_CREATED: An agent generator instance is created.
        AGENT_GENERATOR_UPDATED: An agent generator's configuration is updated.
        AGENT_GENERATOR_DELETED: An agent generator is deleted.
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
        TASK_COMPLETED: An agent completes a task.
        TASK_DELETED: A retained task record is deleted.
        CHANNEL_OPENED: A channel is opened.
        CHANNEL_DISPOSED: A channel is disposed.
        USER_LOGGED_IN: A user signs in.
        USER_UPDATED: A session's display name, username, role or permissions change.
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
        CREDENTIAL_CREATED: A credential is created.
        CREDENTIAL_UPDATED: A credential is updated, or a new harvest merged into it.
        CREDENTIAL_DELETED: A credential is deleted.
        CREDENTIALS_BULK_INGESTED: A batch of credentials is ingested in one operation.
        STAGE_CREATED: A stage is created.
        STAGE_UPDATED: A stage is updated.
        STAGE_DELETED: A stage is deleted.
        STAGE_SERVED: A stage is served to a consumer.
        ENCRYPTION_KEY_CREATED: An encryption key or certificate is created.
        ENCRYPTION_KEY_UPDATED: An encryption key's metadata is updated.
        ENCRYPTION_KEY_DELETED: An encryption key is deleted.
        ENCRYPTION_PROFILE_CREATED: An encryption profile is created.
        ENCRYPTION_PROFILE_UPDATED: An encryption profile is updated.
        ENCRYPTION_PROFILE_DELETED: An encryption profile is deleted.
    """

    SERVER_STARTED = "SERVER_STARTED"
    SERVER_STOPPING = "SERVER_STOPPING"

    LISTENER_CREATED = "LISTENER_CREATED"
    LISTENER_UPDATED = "LISTENER_UPDATED"
    LISTENER_DELETED = "LISTENER_DELETED"
    LISTENER_STARTED = "LISTENER_STARTED"
    LISTENER_STOPPED = "LISTENER_STOPPED"
    LISTENER_CANCELLED = "LISTENER_CANCELLED"
    LISTENER_COMPLETED = "LISTENER_COMPLETED"
    LISTENER_RUNTIME_ERRORED = "LISTENER_RUNTIME_ERRORED"
    LISTENER_FATAL = "LISTENER_FATAL"

    AGENT_GENERATOR_CREATED = "AGENT_GENERATOR_CREATED"
    AGENT_GENERATOR_UPDATED = "AGENT_GENERATOR_UPDATED"
    AGENT_GENERATOR_DELETED = "AGENT_GENERATOR_DELETED"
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
    TASK_COMPLETED = "TASK_COMPLETED"
    TASK_DELETED = "TASK_DELETED"

    CHANNEL_OPENED = "CHANNEL_OPENED"
    CHANNEL_DISPOSED = "CHANNEL_DISPOSED"

    USER_LOGGED_IN = "USER_LOGGED_IN"
    USER_UPDATED = "USER_UPDATED"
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

    CREDENTIAL_CREATED = "CREDENTIAL_CREATED"
    CREDENTIAL_UPDATED = "CREDENTIAL_UPDATED"
    CREDENTIAL_DELETED = "CREDENTIAL_DELETED"
    CREDENTIALS_BULK_INGESTED = "CREDENTIALS_BULK_INGESTED"

    STAGE_CREATED = "STAGE_CREATED"
    STAGE_UPDATED = "STAGE_UPDATED"
    STAGE_DELETED = "STAGE_DELETED"
    STAGE_SERVED = "STAGE_SERVED"

    ENCRYPTION_KEY_CREATED = "ENCRYPTION_KEY_CREATED"
    ENCRYPTION_KEY_UPDATED = "ENCRYPTION_KEY_UPDATED"
    ENCRYPTION_KEY_DELETED = "ENCRYPTION_KEY_DELETED"

    ENCRYPTION_PROFILE_CREATED = "ENCRYPTION_PROFILE_CREATED"
    ENCRYPTION_PROFILE_UPDATED = "ENCRYPTION_PROFILE_UPDATED"
    ENCRYPTION_PROFILE_DELETED = "ENCRYPTION_PROFILE_DELETED"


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


class CredentialType(StrEnum):
    """The kind of secret a harvested credential holds."""

    PASSWORD = "PASSWORD"
    NTLM_HASH = "NTLM_HASH"
    KERBEROS_KEY = "KERBEROS_KEY"
    KERBEROS_TICKET = "KERBEROS_TICKET"
    SSH_KEY = "SSH_KEY"
    API_TOKEN = "API_TOKEN"
    HASH = "HASH"
    OTHER = "OTHER"


class CredentialStatus(StrEnum):
    """Whether a harvested credential has been verified against its target."""

    UNVERIFIED = "UNVERIFIED"
    VALID = "VALID"
    INVALID = "INVALID"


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
    """What a channel does with messages that its receiver has not read yet.

    RELIABLE keeps them all and blocks the sender once the buffer is full, so no message is
    dropped while a peer is attached. LATEST keeps only the last one and never blocks the
    sender.
    """

    RELIABLE = "RELIABLE"
    LATEST = "LATEST"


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


class StageSourceType(StrEnum):
    """Repository that backs a hosted stage."""

    PAYLOAD = "PAYLOAD"
    ASSET = "ASSET"


class StageStatus(StrEnum):
    """Current availability of a hosted stage.

    `ACTIVE` serves deliveries normally. `DISABLED` is paused by an operator.
    `EXHAUSTED` has reached its `max_downloads` limit and refuses further deliveries
    until updated or deleted. `RESOURCE_MISSING` has lost its payload or asset, which was
    deleted or is missing on disk. It takes precedence over the other statuses.
    """

    ACTIVE = "ACTIVE"
    DISABLED = "DISABLED"
    EXHAUSTED = "EXHAUSTED"
    RESOURCE_MISSING = "RESOURCE_MISSING"


class EncryptionKeyKind(StrEnum):
    """What a managed encryption key holds.

    SYMMETRIC is a single secret key. ASYMMETRIC is a public/private keypair.
    TLS_CERTIFICATE is an X.509 certificate with its private key.
    """

    SYMMETRIC = "SYMMETRIC"
    ASYMMETRIC = "ASYMMETRIC"
    TLS_CERTIFICATE = "TLS_CERTIFICATE"


class EncryptionKeyAlgorithm(StrEnum):
    """The algorithm a managed encryption key is for.

    Symmetric algorithms are mode-scoped (an AES key for GCM is a different algorithm
    from the same-sized key for CBC) so a key cannot be reused across cipher modes or
    across algorithms by accident.
    """

    AES_128_GCM = "AES_128_GCM"
    AES_192_GCM = "AES_192_GCM"
    AES_256_GCM = "AES_256_GCM"
    AES_128_CBC = "AES_128_CBC"
    AES_192_CBC = "AES_192_CBC"
    AES_256_CBC = "AES_256_CBC"
    CHACHA20_POLY1305 = "CHACHA20_POLY1305"
    HMAC_SHA256 = "HMAC_SHA256"
    XOR = "XOR"

    X25519 = "X25519"
    ED25519 = "ED25519"
    RSA_2048 = "RSA_2048"
    RSA_3072 = "RSA_3072"
    RSA_4096 = "RSA_4096"

    TLS_ECDSA = "TLS_ECDSA"
    TLS_RSA = "TLS_RSA"
