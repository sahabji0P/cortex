"""Times as a model reads them: how long ago, and how long."""

from datetime import UTC, datetime, timedelta

import pytest

from app.core.times import ago, lasted

_NOW = datetime(2026, 11, 30, 9, 30, tzinfo=UTC)


@pytest.mark.parametrize(
    ("seconds", "said"),
    [
        (0, "0 seconds"),
        (1, "1 second"),
        (59.9, "59 seconds"),
        (60, "1 minute"),
        (179, "2 minutes"),
        (3_600, "1 hour"),
        (7_300, "2 hours"),
        (86_400 * 3 + 5, "3 days"),
    ],
)
def test_a_stretch_of_time_is_said_in_its_largest_whole_unit(seconds: float, said: str) -> None:
    assert lasted(seconds) == said


@pytest.mark.parametrize(
    ("before", "said"),
    [
        (timedelta(seconds=3), "just now"),
        (timedelta(seconds=-5), "just now"),
        (timedelta(seconds=40), "40 seconds ago"),
        (timedelta(minutes=3, seconds=20), "3 minutes ago"),
        (timedelta(hours=5), "5 hours ago"),
    ],
)
def test_a_time_is_said_as_how_long_ago_it_was(before: timedelta, said: str) -> None:
    assert ago(_NOW - before, _NOW) == said
    # One read back from the database has no zone: it was written in UTC.
    assert ago((_NOW - before).replace(tzinfo=None), _NOW) == said
