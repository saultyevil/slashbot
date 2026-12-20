import datetime
from zoneinfo import ZoneInfo

LONDON = ZoneInfo("Europe/London")


def add_days_to_datetime(now: datetime.datetime, original_date: datetime.datetime, days_to_add: float) -> float:
    """Measure elapsed seconds after adding calendar days in local time.

    Parameters
    ----------
    now: datetime.datetime:
        The current datetime.
    original_date: datetime.datetime
        The datetime to calculate from.
    days_to_add: float
        The number of additional days to sleep for

    Returns
    -------
    float
        The number of seconds to sleep for.

    """
    if days_to_add < 0:
        msg = "Invalid value for days_to_add, cannot be < 0"
        raise ValueError(msg)
    if not isinstance(original_date, datetime.datetime):
        msg = "Need to pass time as a datetime.datetime"
        raise TypeError(msg)

    next_date = original_date + datetime.timedelta(days=days_to_add)
    return (next_date.astimezone(datetime.UTC) - now.astimezone(datetime.UTC)).total_seconds()


def calculate_seconds_until(weekday: int, hour: int, minute: int, frequency_days: int) -> float:
    """Calculate elapsed seconds until a London wall-clock time.

    If the requested moment is time is beyond the current time, the number of
    days provided in frequency are added.

    Parameters
    ----------
    weekday : int
        An integer representing the weekday, where Monday is 0. If < 0, the
        current day is used.
    hour : int
        The hour for the requested time.
    minute : int
        The minute for the requested time.
    frequency_days : int
        The frequency at which to repeat this, in days.

    Returns
    -------
    float
        The time to sleep for in seconds.

    """
    if frequency_days < 0:
        msg = "Invalid value for frequency, cannot be < 0"
        raise ValueError(msg)
    if not isinstance(weekday, int) or weekday > 6:  # noqa: PLR2004
        msg = "Invalid value for weekday: 0 <= weekday <= 6 and must be int"
        raise ValueError(msg)

    now = datetime.datetime.now(LONDON)

    if weekday < 0:
        weekday = now.weekday()

    day_delta = now + datetime.timedelta(days=(weekday - now.weekday()) % 7)
    next_date = datetime.datetime(
        year=day_delta.year,
        month=day_delta.month,
        day=day_delta.day,
        hour=hour,
        minute=minute,
        second=0,
        tzinfo=now.tzinfo,
    )
    sleep_for_seconds = add_days_to_datetime(now, next_date, 0)

    if sleep_for_seconds <= 0:
        sleep_for_seconds = add_days_to_datetime(now, next_date, frequency_days)

    return sleep_for_seconds
