async def reported(plugin, entry_type):
    """The messages of the plugin's event log entries of `entry_type`."""
    return [
        entry.message
        for entry in await plugin.event_logger.get_events(limit=1000)
        if entry.event_type == entry_type
    ]
