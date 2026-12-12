"""Convert stored UTC timestamps to the shop's local time for display."""
from datetime import datetime, timezone


def local(value: datetime) -> datetime:
    """A stored (UTC) timestamp in the server's local timezone."""
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone()
