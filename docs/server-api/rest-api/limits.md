# Request and Rate Limits

Request body limits and rate limits are enforced in middleware and route decorators rather
than in OpenAPI request schemas.

## Request body size limits

The server checks request body sizes before routing or parsing the body:

| Endpoint                  | Maximum body size | Chunked (`Transfer-Encoding`) | Rejection response |
|---------------------------|-------------------|-------------------------------|--------------------|
| `POST /api/login`         | 64 KiB            | Rejected                      | Empty `401` |
| `POST /api/assets`        | No cap            | Allowed                       | N/A |
| All other REST endpoints  | 1 MiB             | Rejected                      | `413` (`CONTENT_TOO_LARGE_ERROR`) |

Except for `POST /api/assets`, requests with a body must declare a `Content-Length`
header rather than using chunked transfer encoding. To send large files to the server,
upload them as assets and reference them by `resource_id`.

## Rate limits

Rate limits are enforced per client IP address:

| Endpoint               | Limit         | When exceeded                                                                         |
|------------------------|---------------|---------------------------------------------------------------------------------------|
| `POST /api/login`      | 5 per minute  | Empty `401` (masked like any other failed login).                                     |
| `POST /api/ws/tickets` | 20 per minute | `429` (`TOO_MANY_REQUESTS_ERROR`) with a generic message that omits the limit string. |

Set [`server.rate_limiting`](../../server-usage/server-configuration.md#server-section) to
`false`, or start the server with `--no-rate-limiting`, to turn both off, for example to run
tests against a server. The login limit slows down the guessing of passwords, so leave it on
for a server that others can reach.
