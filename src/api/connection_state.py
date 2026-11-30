"""Derive a synthetic device's connection state from its latest reading."""

import re
from datetime import datetime, timedelta


def derive_connection_state(latest_reading_at: str, now: datetime) -> str:
    """Return connection state using elapsed seconds, including fractions."""
    if not isinstance(latest_reading_at, str) or re.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z",
        latest_reading_at,
    ) is None:
        raise ValueError("latest_reading_at must be an ISO-8601 UTC timestamp")
    if not isinstance(now, datetime) or now.tzinfo is None:
        raise ValueError("now must be a timezone-aware UTC datetime")
    if now.utcoffset() != timedelta(0):
        raise ValueError("now must be a timezone-aware UTC datetime")

    try:
        reading_at = datetime.fromisoformat(latest_reading_at[:-1] + "+00:00")
    except (TypeError, ValueError) as exc:
        raise ValueError(
            "latest_reading_at must be an ISO-8601 UTC timestamp"
        ) from exc

    if reading_at.utcoffset() != timedelta(0):
        raise ValueError("latest_reading_at must be an ISO-8601 UTC timestamp")

    age_seconds = (now - reading_at).total_seconds()
    if age_seconds < 15:
        return "connected"
    if age_seconds <= 30:
        return "delayed"
    return "disconnected"
