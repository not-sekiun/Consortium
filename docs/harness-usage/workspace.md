# Workspace and Background Jobs

## `workspace` section

The optional `workspace` section in the [harness configuration](harness-configuration.md)
enables file tools and a shell. Without it the agent has neither.

| Setting | Description | If omitted |
|---------|-------------|------------|
| `root` | The folder the file tools are kept to, relative to the project root unless absolute. Created if missing. The shipped config uses the project's `workspace/` folder. | Required |
| `command_timeout_seconds` | Time limit for foreground commands in seconds. Background jobs have no time limit. | `120` |

| Tool | Description | Risk |
|------|-------------|------|
| `list_files` | List files and folders that match a pattern. | safe |
| `search_files` | Find the lines that contain a text. Skips every file that `read_file` would not read as a safe call, your [rules](permissions.md#permission-rules) included. | safe |
| `read_file` | Read a text file, in parts if it is long. | safe, or risky for files that may hold secrets (`.env`, `*.pem`, `id_rsa` and so on) |
| `write_file` | Create or replace a text file. | risky |
| `edit_file` | Replace one piece of text that occurs exactly once. | risky |
| `run_shell` | Run a command in PowerShell on Windows, or Bash (else `sh`) on Linux and macOS. Set `background: true` to launch long-running programs in the background and get a `job_id`. | risky |
| `manage_shell_job` | List background shell jobs (`list`), read status and incremental output (`output`), or stop a job and its child processes (`stop`). | safe |

The file tools treat these paths as forbidden:

- anything outside `root`, including through `..`, an absolute path or a link
- a file inside `root` by any path other than its plain one from `root`, such as an
  absolute path or one through a link: the agent is told which path to use
- a path that starts with `workspace/`, unless `root` has a folder of that name: the agent is
  told which path to use
- the harness's own config file and audit log folder
- for writing, anything in a `.git` folder and any file with more than one hard link
- on Windows, names with a special meaning, such as `NUL` or `file.txt:stream`, and
  network paths such as `\\host\share`

!!! warning
    `root` does not confine shell commands. They start there, but can reach everything
    your account can, the harness's config included. Read each command before approving
    it, and only use `allow_all` in a container or virtual machine you can throw away.

These limits apply to every shell command:

- A few obviously destructive commands, such as deleting a drive or home folder or
  formatting a disk, are forbidden. This catches accidents, not a determined attempt.
- The harness stops a running command if it detects more than 20 MiB of combined
  output. Foreground commands also stop at the configured timeout or on `Ctrl+C`.
- Commands receive no input on standard input.
- Environment variables whose names look like secrets, such as `OPENAI_API_KEY`, are not
  passed on.
- Long foreground output is shortened to its start and end.

## Background jobs

Up to 10 jobs can run at once. They continue across turns, including after `/clear`.
The status bar shows the running count while any jobs are active, then the number of
finished jobs still available. The harness retains the 20 most recently finished
jobs and their temporary logs, skipping logs still being read during cleanup.

`/jobs clear` removes finished jobs and their logs. `/jobs stop all` requests that
all running jobs stop. On a clean exit the harness stops background jobs and cleans
up temporary logs, including at the end of a one-shot prompt.

On Windows, job objects also terminate the processes if the harness exits abruptly.
On Linux and macOS, abrupt termination can leave child processes running. Processes
that start a separate session can also survive a stop request.
