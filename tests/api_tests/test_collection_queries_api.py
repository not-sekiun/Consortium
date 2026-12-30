# The query parameters of the list routes. What each does with every value is tested with
# the database classes.
import io

import pytest

from consortium.framework.channels import ChannelDirection, ChannelSpec
from consortium.server.objects.remote_provider_objects import RemoteProvider
from consortium.server.server_services import ServerServices

pytestmark = pytest.mark.anyio

_NO_ID = "00000000-0000-4000-8000-000000000000"

_SORTED_LISTS = [
    "/api/agents",
    "/api/agent-generators",
    "/api/agent-templates",
    "/api/artifacts",
    "/api/assets",
    "/api/listeners",
    "/api/listener-templates",
    "/api/payloads",
    "/api/roles",
    "/api/stages",
    "/api/tasks",
    "/api/users",
    "/api/user-accounts",
    "/api/credentials",
]
_LISTS = [*_SORTED_LISTS, "/api/remote-providers", "/api/ws/channels"]


@pytest.fixture
async def tasks(admin_client, mock_agent):
    submitted = []
    for command in ("mock_cmd", "mock_blocking_cmd"):
        response = await admin_client.post(
            f"/api/agents/{mock_agent['agent_id']}/tasks",
            json={"command": command, "arguments": {}},
        )
        assert response.status_code == 201, response.text
        submitted.append(response.json())
    return submitted


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ({}, ["mock_cmd", "mock_blocking_cmd"]),
        ({"sort": "-datetime_created"}, ["mock_blocking_cmd", "mock_cmd"]),
        ({"search": "BLOCKING"}, ["mock_blocking_cmd"]),
        ({"limit": 1}, ["mock_cmd"]),
        ({"offset": 1}, ["mock_blocking_cmd"]),
        ({"id": [1]}, ["mock_blocking_cmd"]),
        ({"id_prefix": 0}, ["mock_cmd"]),
    ],
)
async def test_task_list_parameters_reach_the_result(
    admin_client, tasks, query, expected
):
    # An `id` or `id_prefix` in the table is the position of the task it names.
    if "id" in query:
        query = {"id": [tasks[position]["task_id"] for position in query["id"]]}
    if "id_prefix" in query:
        query = {"id_prefix": tasks[query["id_prefix"]]["task_id"].upper()}

    response = await admin_client.get(
        "/api/tasks", params={"agent_id": tasks[0]["agent_id"]} | query
    )

    assert response.status_code == 200, response.text
    assert [task["command"] for task in response.json()] == expected


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ({}, ["admin", "operator", "spectator"]),
        ({"sort": "-username"}, ["spectator", "operator", "admin"]),
        ({"search": "TOR"}, ["operator", "spectator"]),
        ({"limit": 1}, ["admin"]),
        ({"offset": 2}, ["spectator"]),
        ({"id_prefix": "operator"}, ["operator"]),
        ({"role_id": "operator"}, ["operator"]),
    ],
)
async def test_user_account_list_parameters_reach_the_result(
    admin_client, query, expected
):
    accounts = {
        account["username"]: account
        for account in (await admin_client.get("/api/user-accounts")).json()
    }
    # Other tests may add accounts, so only the three of the test server are listed.
    # An `id_prefix` or `role_id` in the table names the account to take it from.
    if "id_prefix" in query:
        query = {"id_prefix": accounts[query["id_prefix"]]["user_account_id"]}
    if "role_id" in query:
        query = {"role_id": accounts[query["role_id"]]["role"]["role_id"]}
    ids = [
        accounts[username]["user_account_id"]
        for username in ("admin", "operator", "spectator")
    ]

    response = await admin_client.get("/api/user-accounts", params={"id": ids} | query)

    assert response.status_code == 200, response.text
    assert [account["username"] for account in response.json()] == expected


@pytest.fixture
async def credentials(admin_client):
    created = []
    for username in ("bob", "alice"):
        response = await admin_client.post(
            "/api/credentials",
            json={
                "secret": f"secret-of-{username}",
                "secret_type": "PASSWORD",
                "username": username,
                "realm": "LISTED",
            },
        )
        assert response.status_code == 200, response.text
        created.append(response.json()["credential"])
    yield created
    # The server is shared, and other tests expect it to hold no credentials.
    for credential in created:
        response = await admin_client.delete(
            f"/api/credentials/{credential['credential_id']}"
        )
        assert response.is_success, response.text


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ({}, ["bob", "alice"]),
        ({"sort": "username"}, ["alice", "bob"]),
        ({"search": "ALI"}, ["alice"]),
        ({"limit": 1}, ["bob"]),
        ({"offset": 1}, ["alice"]),
        ({"id": [1]}, ["alice"]),
        ({"id_prefix": 0}, ["bob"]),
    ],
)
async def test_credential_list_parameters_reach_the_result(
    admin_client, credentials, query, expected
):
    # An `id` or `id_prefix` in the table is the position of the credential it names.
    if "id" in query:
        query = {
            "id": [credentials[position]["credential_id"] for position in query["id"]]
        }
    if "id_prefix" in query:
        query = {"id_prefix": credentials[query["id_prefix"]]["credential_id"]}

    response = await admin_client.get(
        "/api/credentials", params={"realm": "LISTED"} | query
    )

    assert response.status_code == 200, response.text
    assert [credential["username"] for credential in response.json()] == expected


@pytest.fixture
async def agents(services: ServerServices, mock_agent):
    second = await services.agents.register(
        listener_id=mock_agent["listener_id"],
        agent_type="mock_alpha",
        name="listed-agent",
        hostname="listed-host",
    )
    yield [mock_agent["agent_id"], str(second.agent_id)]
    await services.agents.deregister(agent_id=second.agent_id)


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ({}, ["test-agent", "listed-agent"]),
        ({"sort": "name"}, ["listed-agent", "test-agent"]),
        ({"search": "LISTED-HOST"}, ["listed-agent"]),
        ({"limit": 1}, ["test-agent"]),
        ({"offset": 1}, ["listed-agent"]),
        ({"id": [1]}, ["listed-agent"]),
        ({"id_prefix": 0}, ["test-agent"]),
        ({"agent_type": "mock_beta"}, []),
        ({"status": "ACTIVE"}, []),
        ({"status": "ORPHANED"}, ["test-agent", "listed-agent"]),
        ({"listener_id": _NO_ID}, []),
    ],
)
async def test_agent_list_parameters_reach_the_result(
    admin_client, agents, mock_agent, query, expected
):
    # An `id` or `id_prefix` in the table is the position of the agent it names.
    if "id" in query:
        query = {"id": [agents[position] for position in query["id"]]}
    if "id_prefix" in query:
        query = {"id_prefix": agents[query["id_prefix"]]}

    response = await admin_client.get(
        "/api/agents", params={"listener_id": mock_agent["listener_id"]} | query
    )

    assert response.status_code == 200, response.text
    assert [agent["name"] for agent in response.json()] == expected


@pytest.fixture
async def stages(admin_client):
    response = await admin_client.post(
        "/api/assets",
        files={"file": ("listed.bin", io.BytesIO(b"listed"))},
        data={"is_directory": "false", "name": "listed.bin"},
    )
    assert response.status_code == 201, response.text
    asset_id = response.json()["resource_id"]
    created = []
    for name, enabled in (("zulu", True), ("alpha", False)):
        response = await admin_client.post(
            "/api/stages",
            json={
                "source_type": "ASSET",
                "resource_id": asset_id,
                "name": name,
                "enabled": enabled,
            },
        )
        assert response.status_code == 201, response.text
        created.append(response.json())
    yield created
    for stage in created:
        response = await admin_client.delete(f"/api/stages/{stage['stage_id']}")
        assert response.is_success, response.text
    response = await admin_client.delete(f"/api/assets/{asset_id}")
    assert response.is_success, response.text


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ({}, ["zulu", "alpha"]),
        ({"sort": "name"}, ["alpha", "zulu"]),
        ({"search": "ALPH"}, ["alpha"]),
        ({"limit": 1}, ["zulu"]),
        ({"offset": 1}, ["alpha"]),
        ({"id": [1]}, ["alpha"]),
        ({"id_prefix": 0}, ["zulu"]),
        ({"enabled": "false"}, ["alpha"]),
        ({"resource_id": _NO_ID}, []),
    ],
)
async def test_stage_list_parameters_reach_the_result(
    admin_client, stages, query, expected
):
    # An `id` or `id_prefix` in the table is the position of the stage it names.
    if "id" in query:
        query = {"id": [stages[position]["stage_id"] for position in query["id"]]}
    if "id_prefix" in query:
        query = {"id_prefix": stages[query["id_prefix"]]["stage_id"]}

    response = await admin_client.get(
        "/api/stages", params={"resource_id": stages[0]["resource_id"]} | query
    )

    assert response.status_code == 200, response.text
    assert [stage["name"] for stage in response.json()] == expected


_ID = "00000000-0000-4000-8000-000000000001"


@pytest.mark.parametrize("path", _LISTS)
@pytest.mark.parametrize(
    "query",
    [
        {"id": "not-a-uuid"},
        {"id": [_ID, "not-a-uuid"]},
        {"id": [_ID] * 101},
        {"id_prefix": ""},
        {"id_prefix": "xyz"},
        {"id_prefix": "-"},
        {"id_prefix": "0" * 37},
        {"limit": 0},
        {"limit": 1001},
        {"offset": -1},
        {"offset": 10**30},
    ],
)
async def test_list_parameters_are_validated(admin_client, path, query):
    response = await admin_client.get(path, params=query)

    assert response.status_code == 422, response.text
    error = response.json()["error"]
    assert error["code"] == "UNPROCESSABLE_ENTITY_ERROR"
    (invalid,) = error["detail"]["validation_errors"]
    assert invalid["loc"][:2] == ["query", next(iter(query))]


@pytest.mark.parametrize("path", _SORTED_LISTS)
async def test_an_unknown_sort_is_refused(admin_client, path):
    response = await admin_client.get(path, params={"sort": "password_hash"})

    assert response.status_code == 422, response.text


@pytest.mark.parametrize("path", _LISTS)
async def test_list_parameters_are_accepted_up_to_their_maximum(admin_client, path):
    response = await admin_client.get(
        path, params={"id": [_ID] * 100, "limit": 1000, "offset": 2**31 - 1}
    )

    assert response.status_code == 200, response.text
    assert response.json() == []


# Two things of each of the other types: the ID key of their list, and the two IDs in the
# order of the list without parameters. Where a name can be chosen it is `zulu` for the
# one created first and `alpha` for the second.
@pytest.fixture
async def assets(services: ServerServices):
    created = [
        await services.assets.create_file(content="x", name=name)
        for name in ("zulu", "alpha")
    ]
    yield "resource_id", [str(asset.resource_id) for asset in created]
    for asset in created:
        await services.assets.delete(resource_id=asset.resource_id)


@pytest.fixture
async def artifacts(services: ServerServices):
    created = [
        await services.artifacts.create_file(content="x", name=name)
        for name in ("zulu", "alpha")
    ]
    yield "resource_id", [str(artifact.resource_id) for artifact in created]
    for artifact in created:
        await services.artifacts.delete(resource_id=artifact.resource_id)


@pytest.fixture
async def payloads(services: ServerServices, load_mock_agent_profiles):
    templates = [
        services.agent_templates.get_by_label(label=f"consortium.agents.mock_{number}")
        for number in (1, 2)
    ]
    created = [
        await services.payloads.create_file(
            agent_template_id=template.agent_template_id,
            build_parameters={},
            content="x",
            name=name,
        )
        for template, name in zip(templates, ("zulu", "alpha"), strict=True)
    ]
    yield "resource_id", [str(payload.resource_id) for payload in created]
    for payload in created:
        await services.payloads.delete(resource_id=payload.resource_id)


@pytest.fixture
async def listeners(
    admin_client, services: ServerServices, load_mock_listener_profiles
):
    created = []
    for number, name in ((1, "zulu"), (2, "alpha")):
        template = services.listener_templates.get_by_label(
            label=f"consortium.listeners.mock_{number}"
        )
        created.append(
            services.listeners.create(
                listener_template_id=template.listener_template_id,
                parameters={
                    key: option.default_value
                    for key, option in template.options.items()
                },
                name=name,
            )
        )
    yield "listener_id", [str(listener.listener_id) for listener in created]
    for listener in created:
        response = await admin_client.delete(f"/api/listeners/{listener.listener_id}")
        assert response.is_success, response.text


@pytest.fixture
async def agent_generators(
    admin_client, services: ServerServices, load_mock_agent_profiles
):
    created = []
    for number, name in ((1, "zulu"), (2, "alpha")):
        template = services.agent_templates.get_by_label(
            label=f"consortium.agents.mock_{number}"
        )
        created.append(
            services.agent_generators.create(
                agent_template_id=template.agent_template_id,
                parameters={
                    key: option.default_value
                    for key, option in template.options.items()
                },
                name=name,
            )
        )
    yield (
        "agent_generator_id",
        [str(generator.agent_generator_id) for generator in created],
    )
    for generator in created:
        response = await admin_client.delete(
            f"/api/agent-generators/{generator.agent_generator_id}"
        )
        assert response.is_success, response.text


@pytest.fixture
async def agent_templates(services: ServerServices, load_mock_agent_profiles):
    yield (
        "agent_template_id",
        [
            str(
                services.agent_templates.get_by_label(
                    label=f"consortium.agents.mock_{number}"
                ).agent_template_id
            )
            for number in (1, 2)
        ],
    )


@pytest.fixture
async def listener_templates(services: ServerServices, load_mock_listener_profiles):
    yield (
        "listener_template_id",
        [
            str(
                services.listener_templates.get_by_label(
                    label=f"consortium.listeners.mock_{number}"
                ).listener_template_id
            )
            for number in (1, 2)
        ],
    )


@pytest.fixture
async def users(services: ServerServices):
    role = (await services.authorization.get_all_roles())[0].to_reference()
    created = [
        services.users.create(username=name, role=role) for name in ("zulu", "alpha")
    ]
    yield "user_id", [str(user.user_id) for user in created]
    for user in created:
        services.users.delete(user_id=user.user_id)


@pytest.fixture
async def roles(services: ServerServices):
    created = [
        await services.authorization.create_role(
            name=name, description="listed", permissions=[]
        )
        for name in ("zulu", "alpha")
    ]
    # Given by name, which is their default order.
    yield "role_id", [str(role.role_id) for role in reversed(created)]
    for role in created:
        await services.authorization.delete_role(role_id=role.role_id)


@pytest.fixture
async def remote_providers(services: ServerServices):
    created = [
        RemoteProvider(
            provider_name=name, protocol_version="1", remote_address="127.0.0.1"
        )
        for name in ("zulu", "alpha")
    ]
    for provider in created:
        services.remote_providers.add(remote_provider=provider)
    yield "provider_id", [str(provider.provider_id) for provider in created]
    for provider in created:
        services.remote_providers.remove(remote_provider=provider)


@pytest.fixture
async def channels(services: ServerServices):
    created = [
        services.channels.open(
            spec=ChannelSpec(name="listed", direction=ChannelDirection.BIDIRECTIONAL),
            data={},
        )
        for _ in range(2)
    ]
    yield "channel_id", [str(channel.channel_id) for channel in created]
    for channel in created:
        services.channels.dispose(channel_id=channel.channel_id)


# Sets up the fixture a case names. It is not async, as `getfixturevalue` cannot set up
# an async fixture from inside one that is.
@pytest.fixture
def listed(request):
    return request.getfixturevalue(request.param)


# Each query goes with both IDs, and expects the positions of the items it leaves.
_BY_NAME = [
    ({}, [0, 1]),
    ({"sort": "name"}, [1, 0]),
    ({"search": "ALPH"}, [1]),
    ({"limit": 1, "offset": 1}, [1]),
]


@pytest.mark.parametrize(
    ("listed", "path", "cases"),
    [
        ("assets", "/api/assets", [*_BY_NAME, ({"user_account_id": _NO_ID}, [])]),
        ("artifacts", "/api/artifacts", [*_BY_NAME, ({"agent_id": _NO_ID}, [])]),
        (
            "payloads",
            "/api/payloads",
            [*_BY_NAME, ({"agent_type": "mock_beta"}, [1])],
        ),
        (
            "listeners",
            "/api/listeners",
            [
                *_BY_NAME,
                ({"listener_type": "none"}, []),
                ({"status": "RUNNING"}, []),
            ],
        ),
        (
            "agent_generators",
            "/api/agent-generators",
            [
                *_BY_NAME,
                ({"agent_type": "mock_beta"}, [1]),
                ({"status": "RUNNING"}, []),
            ],
        ),
        (
            "agent_templates",
            "/api/agent-templates",
            [
                ({}, [0, 1]),
                ({"sort": "-label"}, [1, 0]),
                ({"search": "AGENT 2"}, [1]),
                ({"agent_type": "mock_beta"}, [1]),
                ({"limit": 1, "offset": 1}, [1]),
            ],
        ),
        (
            "listener_templates",
            "/api/listener-templates",
            [
                ({}, [0, 1]),
                ({"sort": "-label"}, [1, 0]),
                ({"search": "mock_2"}, [1]),
                ({"listener_type": "none"}, []),
                ({"limit": 1, "offset": 1}, [1]),
            ],
        ),
        (
            "users",
            "/api/users",
            [
                ({}, [0, 1]),
                ({"sort": "username"}, [1, 0]),
                ({"search": "ALPH"}, [1]),
                ({"user_account_id": _NO_ID}, []),
                ({"limit": 1, "offset": 1}, [1]),
            ],
        ),
        (
            "roles",
            "/api/roles",
            [
                ({}, [0, 1]),
                ({"sort": "-name"}, [1, 0]),
                ({"search": "ZUL"}, [1]),
                ({"limit": 1, "offset": 1}, [1]),
            ],
        ),
        (
            "remote_providers",
            "/api/remote-providers",
            [({}, [0, 1]), ({"search": "ALPH"}, [1]), ({"limit": 1}, [0])],
        ),
        (
            "channels",
            "/api/ws/channels",
            [({}, [0, 1]), ({"search": "listed"}, []), ({"offset": 1}, [1])],
        ),
    ],
    indirect=["listed"],
)
async def test_list_parameters_reach_the_result(admin_client, listed, path, cases):
    id_key, ids = listed

    for query, expected in cases:
        response = await admin_client.get(path, params={"id": ids} | query)

        assert response.status_code == 200, response.text
        assert [item[id_key] for item in response.json()] == [
            ids[position] for position in expected
        ], query
