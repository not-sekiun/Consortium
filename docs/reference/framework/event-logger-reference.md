# Event Logger

All event recording, progress update, and read methods on `EventLogger` are
asynchronous and must be awaited (for example, `await self.event_logger.info(...)` and
`await self.event_logger.update_progress(...)`). Only `create_child_logger` and the
`subject_id` property are synchronous.

::: consortium.framework._core.event_logging.event_logger.EventLogger
    options:
        inherited_members: false
