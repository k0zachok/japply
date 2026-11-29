"""Date parsing, ported from jobpilot.core.to_iso, returning aware UTC datetimes."""

from datetime import UTC, datetime, tzinfo
from email.utils import parsedate_to_datetime

_MS_THRESHOLD = 1e12


def parse_datetime(value: object, *, naive_tz: tzinfo = UTC) -> datetime | None:
    """Parse unix seconds/milliseconds, ISO 8601 or RFC 822 into an aware UTC datetime.

    Naive values are interpreted in `naive_tz` (the source's documented zone, UTC when undocumented).
    Returns None for empty or unparseable input.
    """
    if value is None or isinstance(value, bool) or value in ("", 0):
        return None
    try:
        if isinstance(value, int | float) or (isinstance(value, str) and value.strip().isdigit()):
            number = float(value) if isinstance(value, int | float) else float(value.strip())
            if number > _MS_THRESHOLD:
                number /= 1000
            return datetime.fromtimestamp(number, tz=UTC)
        if not isinstance(value, str):
            return None
        text = value.strip()
        try:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            parsed = parsedate_to_datetime(text)
    except (ValueError, TypeError, OverflowError, OSError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=naive_tz)
    return parsed.astimezone(UTC)
