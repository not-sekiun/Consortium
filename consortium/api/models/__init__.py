"""Pydantic models and enums shared by the REST and WebSocket APIs.

Fields without defaults are required even when their type allows `None`.
For example, an event log with no progress report still includes
`current_progress` with a JSON value of `null`.
"""
