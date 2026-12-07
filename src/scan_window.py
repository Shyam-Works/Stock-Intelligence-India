"""One UTC event window per run. Standalone commands use the current time."""
import os
from datetime import datetime, timedelta, timezone


def anchor():
    raw = os.environ.get('SI_SCAN_AS_OF')
    if not raw:
        return datetime.now(timezone.utc)
    value = datetime.fromisoformat(raw.replace('Z', '+00:00'))
    if value.tzinfo is None:
        raise ValueError('SI_SCAN_AS_OF must include a timezone')
    return value.astimezone(timezone.utc)


def window():
    end = anchor()
    return end - timedelta(hours=24), end
