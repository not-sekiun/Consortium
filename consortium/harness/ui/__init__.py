"""Interactive terminal UI for the harness.

`harness_ui` coordinates commands and model lifecycle on top of `terminal_app` (the
persistent inline `prompt_toolkit` application). `review_prompt` handles interactive
tool-call approvals and JSON edits, and `terminal`, `banner`, `working`, `reply_view`,
and `arguments_view` handle terminal capabilities and formatting.
"""
