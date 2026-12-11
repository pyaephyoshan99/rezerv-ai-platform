"""Opening periods in the studio timezone, across midnight and DST changes (FR-19).

All comparisons happen on aware datetimes, so DST transitions are handled by zoneinfo.
A closed date cancels the periods that start on that date.
"""

from datetime import date, datetime, timedelta

from whatsapp_ai.language.dates import local_datetime
from whatsapp_ai.models.requests import PolicyContext
from whatsapp_ai.models.studio import OpeningInterval, StudioPolicy

_NEXT_OPENING_SEARCH_DAYS = 14


def _periods_starting_on(
    policy: StudioPolicy, day: date, intervals: list[OpeningInterval] | None = None
) -> list[tuple[datetime, datetime]]:
    """Return the (opens, closes) periods that start on a local day, sorted.

    Args:
        policy: The studio: its timezone and closed dates.
        day: The local day.
        intervals: The weekly hours to use; the opening hours when None.

    Overnight periods close on the next day. A closed date has no periods.
    """
    if day in policy.closed_dates:
        return []
    zone = policy.zone
    periods = []
    for interval in policy.opening_hours if intervals is None else intervals:
        if interval.weekday != day.weekday():
            continue
        opens = local_datetime(day, interval.opens_at, zone)
        closing_day = day + timedelta(days=1) if interval.is_overnight else day
        closes = local_datetime(closing_day, interval.closes_at, zone)
        periods.append((opens, closes))
    return sorted(periods)


def is_open(
    policy: StudioPolicy, moment: datetime, intervals: list[OpeningInterval] | None = None
) -> bool:
    """Whether `moment` falls in a period, including an overnight one from the day before.

    Args:
        policy: The studio: its timezone and closed dates.
        moment: The time to check (timezone-aware).
        intervals: The weekly hours to use; the opening hours when None.
    """
    local_day = moment.astimezone(policy.zone).date()
    # Yesterday's overnight period can still be running.
    for day in (local_day - timedelta(days=1), local_day):
        for opens, closes in _periods_starting_on(policy, day, intervals):
            if opens <= moment < closes:
                return True
    return False


def studio_is_open(policy: StudioPolicy, context: PolicyContext, now: datetime) -> bool:
    """Whether the studio is open now, by the gateway's word or its opening hours."""
    # The gateway saying "open" keeps staff priority even if computed hours say closed.
    return context.business_hours_state == "open" or is_open(policy, now)


def team_is_replying(policy: StudioPolicy, context: PolicyContext, now: datetime) -> bool:
    """Whether the studio's team covers chats now, so the off-hours modes keep the AI quiet.

    The studio's own staff hours when it set them (the gateway's open state, which follows
    the opening hours, does not count then); otherwise whether the studio is open.
    """
    if policy.staff_hours is not None:
        return is_open(policy, now, policy.staff_hours)
    return studio_is_open(policy, context, now)


def next_opening(
    policy: StudioPolicy, moment: datetime, intervals: list[OpeningInterval] | None = None
) -> datetime | None:
    """Return the next opening after `moment` within two weeks, or None if there is none.

    None also when the studio has no opening hours.

    Args:
        policy: The studio: its timezone and closed dates.
        moment: The time to search from (timezone-aware).
        intervals: The weekly hours to use (for example the staff hours); the opening
            hours when None.
    """
    local_day = moment.astimezone(policy.zone).date()
    for offset in range(_NEXT_OPENING_SEARCH_DAYS + 1):
        day = local_day + timedelta(days=offset)
        for opens, _closes in _periods_starting_on(policy, day, intervals):
            if opens > moment:
                return opens
    return None


def describe_weekly_hours(intervals: list[OpeningInterval]) -> list[tuple[int, str]]:
    """Return (weekday, "HH:MM-HH:MM") pairs in weekday order, for building trusted facts.

    Weekday is 0 for Monday.
    """
    ordered = sorted(intervals, key=lambda interval: (interval.weekday, interval.opens_at))
    return [
        (
            interval.weekday,
            f"{interval.opens_at.strftime('%H:%M')}-{interval.closes_at.strftime('%H:%M')}",
        )
        for interval in ordered
    ]
