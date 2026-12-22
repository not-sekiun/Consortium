"""Interactive terminal UI for the harness.

`harness_ui` coordinates commands, model lifecycle, and tool-call approvals on top of
`terminal_app` (the persistent inline `prompt_toolkit` application). `terminal`,
`banner`, `working`, `reply_view`, and `arguments_view` handle terminal capabilities
and formatting.
"""
