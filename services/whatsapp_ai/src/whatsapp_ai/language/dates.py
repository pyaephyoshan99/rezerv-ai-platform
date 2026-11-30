"""Validation of model-extracted dates and times in the studio timezone (FR-03).

The model only proposes strings. They are parsed and checked here; a rejected date or
time is never used for a lookup, and the customer gets the fixed "date not usable" reply.
"""

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from enum import StrEnum
from zoneinfo import ZoneInfo


class DateProblem(StrEnum):
    """Why a model-extracted date or time cannot be used."""

    MALFORMED_DATE = "malformed_date"
    MALFORMED_TIME = "malformed_time"
    PAST_DATE = "past_date"
    PAST_TIME = "past_time"
    BEYOND_BOOKING_HORIZON = "beyond_booking_horizon"
    NONEXISTENT_LOCAL_TIME = "nonexistent_local_time"  # Skipped by a DST change.
    AMBIGUOUS_LOCAL_TIME = "ambiguous_local_time"  # Repeated by a DST change.


@dataclass(frozen=True)
class RequestedMoment:
    """A validated date and/or time in the studio timezone, or the problem that rejected it."""

    requested_date: date | None = None
    requested_time: time | None = None
    problem: DateProblem | None = None

    @property
    def is_valid(self) -> bool:
        """Whether no problem was found."""
        return self.problem is None


def parse_iso_date(value: str) -> date | None:
    """Return a YYYY-MM-DD date, or None for any other format."""
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        return None
    # fromisoformat also accepts compact forms such as 20261108; require YYYY-MM-DD.
    return parsed if len(value) == 10 else None


def parse_clock_time(value: str) -> time | None:
    """Return an HH:MM time, or None for any other format."""
    if len(value) != 5 or value[2] != ":":
        return None
    try:
        return time.fromisoformat(value)
    except ValueError:
        return None


def validate_requested_moment(
    date_text: str | None,
    time_text: str | None,
    timezone: ZoneInfo,
    now: datetime,
    booking_horizon_days: int,
) -> RequestedMoment:
    """Parse and check a model-proposed date and time; the first problem found is returned.

    A date must be today or later and within the booking horizon, counted in the studio's
    local calendar. When both are given, the local time must exist, be unambiguous and be in
    the future.

    Args:
        date_text: The proposed date as YYYY-MM-DD, or None when not given.
        time_text: The proposed time as HH:MM, or None when not given.
        timezone: The studio timezone.
        now: The current moment (timezone-aware).
        booking_horizon_days: How many days ahead of today a date may be.
    """
    local_now = now.astimezone(timezone)
    requested_date = None
    requested_time = None

    if date_text is not None:
        requested_date = parse_iso_date(date_text)
        if requested_date is None:
            return RequestedMoment(problem=DateProblem.MALFORMED_DATE)
        if requested_date < local_now.date():
            return RequestedMoment(problem=DateProblem.PAST_DATE)
        if requested_date > local_now.date() + timedelta(days=booking_horizon_days):
            return RequestedMoment(problem=DateProblem.BEYOND_BOOKING_HORIZON)

    if time_text is not None:
        requested_time = parse_clock_time(time_text)
        if requested_time is None:
            return RequestedMoment(problem=DateProblem.MALFORMED_TIME)

    if requested_date is not None and requested_time is not None:
        problem = _wall_time_problem(requested_date, requested_time, timezone, now)
        if problem is not None:
            return RequestedMoment(problem=problem)

    return RequestedMoment(requested_date=requested_date, requested_time=requested_time)


def _wall_time_problem(
    requested_date: date, requested_time: time, timezone: ZoneInfo, now: datetime
) -> DateProblem | None:
    """Return the DST or past-time problem of a local date and time, or None."""
    wall_time = datetime.combine(requested_date, requested_time)
    earlier = wall_time.replace(tzinfo=timezone, fold=0)
    later = wall_time.replace(tzinfo=timezone, fold=1)

    round_trip = earlier.astimezone(ZoneInfo("UTC")).astimezone(timezone)
    if round_trip.replace(tzinfo=None) != wall_time:
        return DateProblem.NONEXISTENT_LOCAL_TIME
    if earlier.utcoffset() != later.utcoffset():
        return DateProblem.AMBIGUOUS_LOCAL_TIME
    if earlier <= now:
        return DateProblem.PAST_TIME
    return None


def local_datetime(day: date, clock: time, timezone: ZoneInfo) -> datetime:
    """Studio wall time on a date, as an aware datetime (earlier fold on DST overlap)."""
    return datetime.combine(day, clock).replace(tzinfo=timezone)
