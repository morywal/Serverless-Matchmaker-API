"""UTC timestamp helper so every record uses the same ISO-8601 'Z' format."""

from datetime import datetime, timezone


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
