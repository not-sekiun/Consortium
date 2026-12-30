# The query parameters of the list routes. What each does with every value is tested with
# the database classes.
import pytest

pytestmark = pytest.mark.anyio

_LISTS = ["/api/tasks", "/api/user-accounts", "/api/credentials"]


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
        {"sort": "password_hash"},
    ],
)
async def test_list_parameters_are_validated(admin_client, path, query):
    response = await admin_client.get(path, params=query)

    assert response.status_code == 422, response.text
    error = response.json()["error"]
    assert error["code"] == "UNPROCESSABLE_ENTITY_ERROR"
    (invalid,) = error["detail"]["validation_errors"]
    assert invalid["loc"][:2] == ["query", next(iter(query))]


@pytest.mark.parametrize("path", _LISTS)
async def test_list_parameters_are_accepted_up_to_their_maximum(admin_client, path):
    response = await admin_client.get(
        path, params={"id": [_ID] * 100, "limit": 1000, "offset": 2**31 - 1}
    )

    assert response.status_code == 200, response.text
    assert response.json() == []
