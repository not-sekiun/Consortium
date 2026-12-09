from datetime import UTC, datetime


def utc_now() -> datetime:
    # Timezone-aware UTC timestamp. Use this everywhere a datetime is persisted or
    # serialized so stored and emitted timestamps carry an explicit UTC offset instead
    # of an ambiguous naive local time. A naive datetime.now() is only correct when the
    # producer and consumer share a timezone; utc_now removes that hidden assumption.
    # Displaying in local time stays the consumer's job (the client already converts).
    return datetime.now(UTC)
