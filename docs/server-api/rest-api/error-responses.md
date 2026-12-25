# Error Responses

## Standard error envelope

All JSON error responses across the REST API, including FastAPI validation errors and
framework HTTP errors (`404`, `405`, `413`, `429`, `500`, `503`), use Consortium's error
envelope rather than FastAPI's default `{"detail": ...}` structure:

```json
{
  "error": {
    "code": "NOT_FOUND_ERROR",
    "message": "The requested resource could not be found.",
    "detail": null
  }
}
```

| Field           | Description |
|-----------------|-------------|
| `error.code`    | Stable, machine-readable identifier suitable for programmatic error handling. |
| `error.message` | Human-readable error message. |
| `error.detail`  | Optional structured context object, or `null` when no additional fields apply. |

## Validation and database errors

- **Invalid path UUIDs (`422`):** Malformed UUID path parameters are translated into an
  `INVALID_UUID_ERROR` naming the target resource type rather than returning a raw
  Pydantic validation trace.
- **Body and query validation (`422`):** Other validation failures return
  `UNPROCESSABLE_ENTITY_ERROR` with `error.detail.validation_errors`. Each entry contains
  only `type`, `loc`, and `msg`; rejected input values and exception context are omitted
  so sensitive inputs (such as passwords) are never echoed back.
- **Database errors (`500`):** Runtime database failures on account and authentication
  endpoints return `INTERNAL_SERVER_ERROR` without exposing underlying database details.

## Empty responses and `/api/login` masking

Not every error carries a JSON body. Middleware and authentication handlers intentionally
return empty responses in the following cases:

| Condition | Status | Body | Notes |
|-----------|--------|------|-------|
| Missing, invalid, expired, or revoked Bearer token | `401` | Empty | Checked both before reading the request body (middleware) and again after reading it (route dependency). |
| Any failure on `POST /api/login` from an unauthenticated caller | `401` | Empty | Wrong credentials, validation failures (`422`), oversized bodies (`413`), and tripped rate limits (`429`) are all masked as an empty `401` to prevent server fingerprinting. |
| Client IP blocked by `remote_host_whitelist` or `remote_host_blacklist` | `403` | Empty | Distinct from RBAC permission failures, which return `403` with a JSON `FORBIDDEN_ERROR` body. |
