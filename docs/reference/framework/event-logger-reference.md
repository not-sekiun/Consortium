# Event Logger

All event recording, progress update, and read methods on `EventLogger` are
asynchronous and must be awaited (for example, `await self.event_logger.info(...)`,
`await self.event_logger.update_progress(...)`, `await self.event_logger.get_current_progress()`,
and `await self.event_logger.get_total_count()`). Only `create_child_logger` and the
`subject_id` property are synchronous.

::: consortium.framework._core.event_logging.event_logger.EventLogger
    options:
        inherited_members: false
