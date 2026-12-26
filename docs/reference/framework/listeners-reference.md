# Listeners

::: consortium.framework.listeners
    options:
        inherited_members: false
        filters: ['!^_', '!^model_config$', '!^on_(started|stopped)$']

## `BaseListener` start and stop hooks

::: consortium.framework.listeners.BaseListener.on_started
    options:
        heading_level: 3
        show_root_full_path: false
        show_docstring_description: false

Runs in `STARTED`, before the framework schedules `on_running()`.
See [Starting a run](../../framework-api/runnable-lifecycle.md#starting-a-run).

::: consortium.framework.listeners.BaseListener.on_stopped
    options:
        heading_level: 3
        show_root_full_path: false
        show_docstring_description: false

Runs in `STOPPING`, while the hook can still refuse the stop.
See [Stopping and cancelling](../../framework-api/runnable-lifecycle.md#stopping-and-cancelling).
