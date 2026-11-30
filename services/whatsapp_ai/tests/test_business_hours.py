"""Opening periods in the studio timezone (FR-19)."""

from datetime import UTC, date, datetime, time

import pytest

from services.whatsapp_ai.tests.support.factories import build_policy
from whatsapp_ai.models.studio import OpeningInterval, StudioPolicy
from whatsapp_ai.orchestration.business_hours import is_open, next_opening


def singapore(year: int, month: int, day: int, hour: int, minute: int = 0) -> datetime:
    """A datetime in the Asia/Singapore timezone."""
    from zoneinfo import ZoneInfo

    return datetime(year, month, day, hour, minute, tzinfo=ZoneInfo("Asia/Singapore"))


def test_open_and_closed_within_a_day() -> None:
    policy = build_policy()  # Mon-Fri 07:00-21:00, Sat 08:00-18:00.

    assert is_open(policy, singapore(2026, 11, 3, 10))
    assert not is_open(policy, singapore(2026, 11, 3, 21))  # Closing time is exclusive.
    assert not is_open(policy, singapore(2026, 11, 8, 10))  # Sunday.


def test_overnight_interval_spans_midnight() -> None:
    policy = build_policy(
        opening_hours=[OpeningInterval(weekday=4, opens_at=time(18), closes_at=time(2))]
    )

    assert is_open(policy, singapore(2026, 11, 6, 23))  # Friday night.
    assert is_open(policy, singapore(2026, 11, 7, 1, 30))  # Early Saturday.
    assert not is_open(policy, singapore(2026, 11, 7, 2))


def test_closed_date_cancels_opening() -> None:
    policy = build_policy(closed_dates=[date(2026, 11, 4)])

    assert not is_open(policy, singapore(2026, 11, 4, 10))
    assert next_opening(policy, singapore(2026, 11, 3, 22)) == singapore(2026, 11, 5, 7)


def test_next_opening_is_none_without_hours() -> None:
    assert next_opening(build_policy(opening_hours=[]), singapore(2026, 11, 3, 22)) is None


def test_hours_follow_dst_in_the_studio_timezone() -> None:
    policy = build_policy(
        timezone="America/New_York",
        opening_hours=[OpeningInterval(weekday=6, opens_at=time(9), closes_at=time(17))],
    )
    # Sunday 2026-11-01 is the US DST end; 09:00 EST is 14:00 UTC.
    assert is_open(policy, datetime(2026, 11, 1, 14, 30, tzinfo=UTC))
    assert not is_open(policy, datetime(2026, 11, 1, 13, 30, tzinfo=UTC))


def test_invalid_timezone_is_rejected() -> None:
    with pytest.raises(ValueError):
        StudioPolicy(studio_id="s", display_name="S", policy_version="v", timezone="Mars/Base")
