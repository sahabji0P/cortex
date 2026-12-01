"""
Times, as they are kept and sent.

Every time is written in UTC. The database hands them back without a zone, so a time
read from it is given its zone again here: sent to a client without one, it could not be
told from a local time.

A time a model reads is said as how long ago it was (`ago`), and a stretch of time as
how long it lasted (`lasted`), in whole units: "3 minutes ago", "12 seconds".
"""

from datetime import UTC, datetime, timedelta
from typing import Annotated

from pydantic import AfterValidator

__all__ = ["UtcDatetime", "ago", "in_utc", "lasted"]

# The units a stretch of time is said in, the largest first, each in seconds.
_UNITS: tuple[tuple[str, int], ...] = (("day", 86_400), ("hour", 3_600), ("minute", 60))


def in_utc(value: datetime) -> datetime:
    """The same instant, in UTC. A time without a zone was written in UTC."""
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


# A time in a stored document or an answer to a client.
type UtcDatetime = Annotated[datetime, AfterValidator(in_utc)]


def lasted(seconds: float) -> str:
    """How long a stretch of time is, in its largest whole unit: "12 seconds", "1 hour"."""
    whole = max(0, int(seconds))
    unit, size = next(((unit, size) for unit, size in _UNITS if whole >= size), ("second", 1))
    count = whole // size
    return f"{count} {unit}{'' if count == 1 else 's'}"


def ago(at: datetime, now: datetime | None = None) -> str:
    """How long before `now` (now, if not given) `at` was: "3 minutes ago", or "just now"."""
    since = (now or datetime.now(UTC)) - in_utc(at)
    if since < timedelta(seconds=10):
        return "just now"
    return f"{lasted(since.total_seconds())} ago"
