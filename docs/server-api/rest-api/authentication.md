# Authentication and Sessions

Most REST endpoints require a Bearer token in the `Authorization` header. Obtain a token
by sending a `POST` request to `/api/login` with your credentials as form data.

```json title="Response from /api/login"
{
  "access_token": "JWT",
  "token_type": "bearer"
}
```

To retrieve a token from the command line:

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

## Session lifecycle

Access tokens are backed by server-side sessions rather than being purely stateless JWTs:

- **Concurrent sessions:** Calling `POST /api/login` again creates an additional session
  and returns a new token without invalidating existing sessions for that account.
- **Expiration and restarts:** A session expires after `server.sessions.lifetime_hours`
  (24 hours by default) regardless of activity. See
  [Session lifetime](../../server-usage/server-configuration.md#session-lifetime). All
  active sessions are cleared when the server stops or restarts.
- **Logout and revocation:** End the current session with `POST /api/logout`, or terminate
  other sessions with `POST /api/logout/user/{user_id}` or
  `POST /api/logout/user-account/{user_account_id}` (when permitted by your role).
  Deleting an account, changing its password, or changing its role revokes existing
  sessions immediately; see
  [Session revocation](../../server-usage/user-accounts.md#session-revocation).

## Permissions (RBAC)

OpenAPI lists `403` responses on protected endpoints, but does not display which
`UserPermissions` value each route requires. See the
[Permission catalog](../../server-usage/roles-and-permissions.md#permission-catalog) for
the full list of permissions and default roles.

## Authorizing in Swagger UI

1. Open `http://localhost:9999/docs`.
2. Click the **Authorize** button (top right).
3. Enter your `username` and `password` in the top two form fields. Leave `client_id` and
   `client_secret` blank.

Subsequent requests made through Swagger UI include the Bearer token automatically.

## Making authorized requests in code

The example below uses [`requests`](https://pypi.org/project/requests/) to authenticate
and create a session that attaches the token to every request:

```py title="authorized_client.py"
import requests

USERNAME = "admin"  # (1)!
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

    agents = session.get(f"{BASE_URL}/api/agents/all").json()  # (2)!
    print(agents)


if __name__ == "__main__":
    main()
```

1. Set these constants to an account that exists on your server. A new server has no
   accounts; see
   [Creating the first account](../../server-usage/user-accounts.md#creating-the-first-account).
2. Reuse the same `session` object for subsequent requests so the `Authorization` header
   is sent automatically.
