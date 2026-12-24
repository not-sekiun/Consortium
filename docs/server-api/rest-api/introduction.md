The REST API is automatically documented using [OpenAPI](https://www.openapis.org/).
By default, the server listens on all IPv4 interfaces (`0.0.0.0:9999`). On the server
host, open the following URLs in a browser.

| URL                           | Description                        |
|-------------------------------|------------------------------------|
| `http://localhost:9999/docs`  | Swagger UI: interactive reference. |
| `http://localhost:9999/redoc` | ReDoc: readable reference.         |

The examples use the default HTTP configuration. If the server uses
[HTTPS](../../server-usage/server-configuration.md#https), use `https://` throughout
and a hostname or IP address covered by the certificate.

=== "Swagger UI (`/docs`)"

    ![Swagger UI REST API documentation](../../assets/rest_api_documentation_doc_endpoint.png)

=== "ReDoc (`/redoc`)"

    ![ReDoc REST API documentation](../../assets/rest_api_documentation_redoc_endpoint.png)

`GET` requests to `/docs`, `/redoc`, and `/openapi.json` from `127.0.0.1` are permitted
without authentication. Requests from remote clients must pass standard Bearer token
authentication (unauthenticated remote requests receive `401 Unauthorized`).

!!! note
    The [Events WebSocket API](../events-websockets-api/introduction.md) has a
    separate reference for connections, subscriptions and messages.

!!! tip "Calling the REST API from Python"
    You can use the typed async [`consortium.api.rest.RestAPI`](../python-client.md)
    client instead of constructing HTTP requests manually.

## Authentication

!!! note
    Runtime database failures on account and authentication endpoints return HTTP `500`
    without exposing database error details. The fallback to in-memory SQLite applies
    only during startup (see [Server Configuration](../../server-usage/server-configuration.md#database)).
    Account endpoints never return passwords or password hashes, and `422` validation
    errors omit rejected password inputs.

Most endpoints require a Bearer token. Obtain one by sending a `POST` request to
`/api/login` with your credentials as form data.

```json title="Response from /api/login"
{
  "access_token": "JWT",
  "token_type": "bearer"
}
```

To quickly retrieve a token from the command line:

=== "Bash"

    ```bash
    curl -s -X POST http://localhost:9999/api/login \
        -d "username=admin&password=admin" \
        | python3 -c "import sys,json; print(json.load(sys.stdin)['access_token'])"
    ```

=== "PowerShell"

    ```powershell
    (Invoke-RestMethod -Method Post -Uri "http://localhost:9999/api/login" -Body @{username="admin";password="admin"}).access_token
    ```

### Request size

A request body can be at most 1 MiB, or 64 KiB for `/api/login`, and must be sent with a
`Content-Length` header rather than chunked. Anything else is refused with `413`, or an
empty `401` for a login. `POST /api/assets/upload` has no size limit and can be chunked:
upload large files as assets and refer to them by ID.

### Authorizing in Swagger UI

1. Open `http://localhost:9999/docs`.
2. Click the **Authorize** button (top right).
3. Input your `username` and `password` in the top 2 form fields. You can ignore the
   `client_id` and `client_secret` fields.

All subsequent requests made through the UI will include the token automatically.

### Making authorized requests in code

The example below uses the [`requests`](https://pypi.org/project/requests/) library to
authenticate and build a session that automatically attaches the token to every request.

```py title="authorized_client.py"
import requests

USERNAME = "admin"  # (1)
PASSWORD = "admin"
BASE_URL = "http://localhost:9999"


def make_authorized_session(
    username: str, password: str, base_url: str
) -> requests.Session:
    response = requests.post(
        f"{base_url}/api/login",
        data={"username": username, "password": password},
    )
    response.raise_for_status()
    token = response.json()["access_token"]

    session = requests.Session()
    session.headers["Authorization"] = f"Bearer {token}"
    return session


def main() -> None:
    session = make_authorized_session(USERNAME, PASSWORD, BASE_URL)

    agents = session.get(f"{BASE_URL}/api/agents/all").json()  # (2)
    print(agents)


if __name__ == "__main__":
    main()
```

1. Set these constants to an account that exists on your server. A new server has no
   accounts; see
   [Creating the first account](../../server-usage/user-accounts.md#creating-the-first-account).
2. Use the same `session` object for all subsequent requests: the `Authorization`
   header is set once and reused automatically.
