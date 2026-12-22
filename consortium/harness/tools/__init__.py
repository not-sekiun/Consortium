"""Tools exposed to the harness agent.

`consortium_tools` wraps the Consortium server REST API, `file_tools` provides
workspace-confined file operations, and `shell_tool` runs shell commands (using
`windows_job` on Windows to keep child process trees together).
"""
