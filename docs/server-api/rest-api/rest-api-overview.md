# REST API Overview

The REST API is automatically documented using [OpenAPI](https://www.openapis.org/).
By default, the server listens on all IPv4 interfaces (`0.0.0.0:9999`). On the server
host, open the following URLs in a browser:

| URL                           | Description                        |
|-------------------------------|------------------------------------|
| `http://localhost:9999/docs`  | Swagger UI: interactive reference. |
| `http://localhost:9999/redoc` | ReDoc: readable reference.         |

Examples in this section use the default HTTP configuration. If the server uses
[HTTPS](../../server-usage/server-configuration.md#https), use `https://` throughout
and a hostname or IP address covered by the certificate.

=== "Swagger UI (`/docs`)"

    ![Swagger UI REST API documentation](../../assets/rest_api_documentation_doc_endpoint.png)

=== "ReDoc (`/redoc`)"

    ![ReDoc REST API documentation](../../assets/rest_api_documentation_redoc_endpoint.png)

By default, `/docs`, `/redoc`, and `/openapi.json` open only on the server host, without
authentication. Set [`server.api_docs`](../../server-usage/server-configuration.md#api-docs)
to `public` to open them to other hosts, to `authorized` to open them to requests with a
Bearer token, or to `none` to turn them off.

!!! note
    The [Events WebSocket API](../events-websockets-api/events-websocket-api-overview.md)
    and [Remote Providers gRPC API](../remote-providers-api/remote-providers-grpc-api-overview.md)
    have separate documentation for their protocols.

!!! tip "Calling the REST API from Python"
    You can use the typed async [`consortium.api.rest.RestAPI`](../python-client/rest-client.md)
    client instead of constructing HTTP requests manually.

## Guide structure

OpenAPI documents individual endpoints and schemas. The remaining pages in this section
cover behaviors that span multiple endpoints or are enforced outside individual route
schemas:

- [Authentication and Sessions](authentication.md): logging in, Bearer tokens, session
  lifetime and revocation, RBAC permissions, and client examples.
- [Error Responses](error-responses.md): standard JSON error envelope, `422` validation
  formatting, empty `401`/`403` bodies, and `/api/login` anti-fingerprinting.
- [Middleware and Routing](middleware.md): request pipeline order, IP filtering, shutdown
  responses, and extension-mounted HTTP routes.
- [Request and Rate Limits](limits.md): body size limits, `Content-Length` requirements,
  and per-IP rate limits.
- [Pagination](pagination.md): collection vs. detail event log omission and `limit`/`offset`
  query semantics.
- [Resource Workflows](workflows.md): template-to-runnable lifecycles, required option
  defaults over REST, and asynchronous execution.
- [File Transfers](file-transfers.md): uploading assets and downloading files or directory
  archives.
