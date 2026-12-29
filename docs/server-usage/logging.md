# Logging

The server, client and harness each have a `logging` section in their own configuration
file. The server's is in `data/server/server_config.yaml`:

```yaml title="data/server/server_config.yaml"
logging:
  level: INFO
  log_file: "data/server/logs/{time}.log"
  rotation: null
  retention: 1
  log_secrets: false
  log_traceback_variables: false
```

| Component | File | Ships with `log_file` | Differences |
|-----------|------|-----------------------|-------------|
| Server | `data/server/server_config.yaml` | `data/server/logs/{time}.log` | The only one with `log_secrets` |
| [Client](../client-usage/client-configuration.md#logging-section) | `data/client/client_config.yaml` | `data/client/logs/{time}.log` | |
| [Harness](../harness-usage/harness-configuration.md#logging-section) | `data/harness/harness_config.yaml` | `data/harness/logs/{time}.log` | Logs to the file only. No `log_traceback_variables`: its tracebacks never show values |

| Setting       | Description                                                                                                                                                          | If omitted |
|---------------|----------------------------------------------------------------------------------------------------------------------------------------------------------------------|---------------------------------|
| `level`       | The minimum logging level for messages to be logged. One of: `TRACE`, `DEBUG`, `INFO`, `WARNING`, `ERROR`, `CRITICAL`, or `SUCCESS`.                                 | `"INFO"`                        |
| `log_file`    | Path relative to the project root or an absolute path. Supports placeholders such as `{time}`. Use `null` to write no file. | `null` |
| `rotation`    | The condition for rotating log files. A file size (e.g. `"10 MB"`), a time period (e.g. `"1 day"`), a specific time (e.g. `"00:00"`), or `null` to disable rotation. | `null`                          |
| `retention`   | The number of log files to retain before deletion, or a time period (e.g. `"1 week"`). An integer or string, or `null` to keep all logs indefinitely.                | `1`                             |
| `log_secrets` | Whether to log session diagnostics (such as session IDs) in the clear. `false` masks them as `**********`; `true` writes them verbatim. Never affects passwords. See the warning below. | `false`                         |
| `log_traceback_variables` | Whether tracebacks in the logs show the values of the variables in each function and, on the server, the values given to a failed database query. See the warning below. | `false` |

Whether the logs on the terminal are colored is set in the
[`terminal` section](server-configuration.md#terminal-section). Log files never are.

!!! warning "log_secrets exposes session identifiers"
    `log_secrets` is off by default and should stay off outside of local debugging. When
    it is `true`, session diagnostics such as session IDs are written to the logs (and
    any log file) in the clear, and the server emits a `WARNING` once logging is
    configured to make the choice visible. Anyone who can read those logs can use a
    logged session ID while the session is still active.

!!! warning "log_traceback_variables exposes passwords"
    `log_traceback_variables` helps to find out why an unexpected error happened, but the
    values it shows can include account passwords and the database password. Turn it on
    only for local debugging, and delete the logs afterwards. The server and client log a
    `WARNING` when it is on. `--debug` does not turn it on.

## Text from other people

Log messages can contain text that an agent or anyone who can reach the server chose, such
as the username of a failed login. The characters in it that a terminal acts on are
written out, for example as `\x1b`, so it cannot clear the terminal, and every line of a
message after the first is indented, so it cannot pass for another entry. The server does
the same with tracebacks, which therefore have no colors.

## Passwords and secrets in logs

The server and client protect credentials in their logs.

- **Passwords are not logged** unless `log_traceback_variables` is on. This includes
  stored Argon2id password hashes. `log_secrets` does not change this. A password change is logged as an event
  ("Updated password for user account ..."), never with the old or new value.
- **The server masks session diagnostics unless `log_secrets` is on.** Masked values appear as
  `**********`, the same mask Pydantic's `SecretStr` uses.
- **Object representations never contain passwords.** Account and request models keep
  password fields out of their `repr()`, and the client stores passwords as `SecretStr`.
- **Request logs never include bodies.** The client logs one line per REST request with
  the method, URL, status, response length and duration, at `DEBUG` level.
- **Database errors leave out the values given to the query** unless
  `log_traceback_variables` is on, so a failed write does not log what it was writing. The
  database's own message is kept, and some databases quote a value in it: PostgreSQL
  names the conflicting value of a duplicate key.
- **Validation errors are logged and returned without secret inputs,** so a `422` response
  cannot echo or leak the password it carried.

## Command line flags

`consortium server`, `consortium client` and `consortium harness` take the same flags to
override the section for one run:

| Flag | Setting | Description |
|------|---------|-------------|
| `--log-level <level>` | `level` | Lowest severity to log. |
| `-d`, `--debug` | `level` | Same as `--log-level DEBUG`. |
| `--log-file <path>` | `log_file` | File to log to, relative to the current working directory. `none` turns file logging off. |
| `--log-rotation <when>` | `rotation` | When to start a new file, or `none`. |
| `--log-retention <keep>` | `retention` | How many old files to keep, or for how long, or `none`. |
| `--log-secrets`, `--no-log-secrets` | `log_secrets` | Log session identifiers unmasked. Server only. |
| `--log-traceback-variables`, `--no-log-traceback-variables` | `log_traceback_variables` | Show the values of variables in logged tracebacks. Server and client only. |

```shell
uv run consortium.py server --debug --log-file none
```

??? note "More on logging configuration"
    Internally Consortium uses the `Loguru` logging library. For more information about the
    logging configuration options, refer to the
    [Loguru documentation](https://loguru.readthedocs.io/en/stable/api/logger.html#configuration).
