# Logging

The server reads `data/server/logging_config.json`. The shipped file enables console
and file logging. It omits `log_secrets`, so the server masks session identifiers.

```json title="logging_config.json"
{
    "level": "INFO",
    "log_file": "data/server/logs/{time}.log",
    "rotation": null,
    "retention": 1,
    "colorize": true
}
```

The client reads `data/client/logging_config.json`. Its shipped file uses
`data/client/logs/{time}.log`. Both files use the defaults below for omitted fields.
Only the server accepts `log_secrets` as a logging setting.

| Field         | Description                                                                                                                                                          | If omitted |
|---------------|----------------------------------------------------------------------------------------------------------------------------------------------------------------------|---------------------------------|
| `level`       | The minimum logging level for messages to be logged. One of: `TRACE`, `DEBUG`, `INFO`, `WARNING`, `ERROR`, `CRITICAL`, or `SUCCESS`.                                 | `"INFO"`                        |
| `log_file`    | Path relative to the project root or an absolute path. Supports placeholders such as `{time}`. Use `null` for console-only logging. | `null` |
| `rotation`    | The condition for rotating log files. A file size (e.g. `"10 MB"`), a time period (e.g. `"1 day"`), a specific time (e.g. `"00:00"`), or `null` to disable rotation. | `null`                          |
| `retention`   | The number of log files to retain before deletion, or a time period (e.g. `"1 week"`). An integer or string, or `null` to keep all logs indefinitely.                | `1`                             |
| `colorize`    | Whether to enable colorized output in the terminal/console. `true` to enable colored log messages in stdout, or `false` to disable.                                  | `true`                          |
| `log_secrets` | Whether to log session diagnostics (such as session IDs) in the clear. `false` masks them as `**********`; `true` writes them verbatim. Never affects passwords. See the warning below. | `false`                         |

!!! warning "log_secrets exposes session identifiers"
    `log_secrets` is off by default and should stay off outside of local debugging. When
    it is `true`, session diagnostics such as session IDs are written to the logs (and
    any log file) in the clear, and the server emits a `WARNING` once logging is
    configured to make the choice visible. Anyone who can read those logs can use a
    logged session ID while the session is still active.

## Passwords and secrets in logs

The server and client protect credentials in their logs.

- **Passwords are never logged.** This includes stored Argon2id password hashes.
  `log_secrets` does not change this. A password change is logged as an event
  ("Updated password for user account ..."), never with the old or new value.
- **The server masks session diagnostics unless `log_secrets` is on.** Masked values appear as
  `**********`, the same mask Pydantic's `SecretStr` uses.
- **Object representations never contain passwords.** Account and request models keep
  password fields out of their `repr()`, and the client stores passwords as `SecretStr`.
- **Request logs never include bodies.** The client logs one line per REST request with
  the method, URL, status, response length and duration, at `DEBUG` level.
- **Database and validation errors are logged and returned without secret inputs,** so a
  failed write or `422` validation error response cannot echo or leak the password it
  carried.

To load a logging configuration file from a different location, use the `-l/--logging-config`
flag when starting the server. Passing `--debug` at startup overrides `level` and raises it
to `DEBUG` for that run.

```shell
uv run consortium.py server -l path/to/custom_logging_config.json
```

??? note "More on logging configuration"
    Internally Consortium uses the `Loguru` logging library. For more information about the
    logging configuration options, refer to the
    [Loguru documentation](https://loguru.readthedocs.io/en/stable/api/logger.html#configuration).
