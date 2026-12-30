# Consortium Eula Agent Handler

Shared agent handler providing the command and capability definitions for all `eula_multi`
agents (both the Python and Golang Eula implementations).

| Property           | Value |
|--------------------|-------|
| Label              | `consortium.handlers.eula` |
| Agent type         | `eula_multi` |
| Extension path     | `handlers/consortium/eula` |
| Enabled by default | Yes |

## Capabilities

| Category   | Capabilities |
|------------|--------------|
| Lifecycle  | `ping`, `sleep`, `delay`, `disconnect`, `kill` |
| Execution  | `shell`, `open` |
| Filesystem | `pwd`, `cd`, `ls`, `cat`, `head`, `tail`, `find`, `grep`, `cp`, `mv`, `rm` |
| Transfers  | `download`, `upload` |
| Processes  | `ps`, `pkill` |

Individual capabilities can be excluded at build time via the agent template's
`capabilities` option; unloaded capabilities are reported when the agent registers.
