import datetime

import pytest

from slashbot import clock
from slashbot.cogs.reminders.cog import Reminders


@pytest.mark.parametrize(
    ("text", "hour"), [("1 July 2027 09:00", 8), ("1 January 2027 09:00", 9), ("1 July 2027 09:00 UTC", 9)]
)
def test_reminder_offset(text: str, hour: int) -> None:
    """Use the requested date's offset or explicit zone.

    Parameters
    ----------
    text : str
        Reminder input.
    hour : int
        Expected UTC hour.

    """
    parsed = Reminders.convert_user_requested_time_to_datetime(text)
    assert parsed.tzinfo is not None
    assert parsed.astimezone(datetime.UTC).hour == hour


@pytest.mark.parametrize(("month", "day", "hours"), [(3, 27, 23), (10, 30, 25)])
def test_weekly_deadline(monkeypatch: pytest.MonkeyPatch, month: int, day: int, hours: int) -> None:
    """Measure the real wait from Saturday to Sunday across UK clock changes.

    Parameters
    ----------
    monkeypatch : pytest.MonkeyPatch
        Replace the clock for this test.
    month, day : int
        Saturday before the transition in 2027.
    hours : int
        Expected elapsed hours.

    """

    class Frozen(datetime.datetime):
        """Return a fixed Saturday morning."""

        @classmethod
        def now(cls, tz: datetime.tzinfo | None = None) -> datetime.datetime:
            """Return the test instant.

            Parameters
            ----------
            tz : datetime.tzinfo, optional
                Requested time zone.

            Returns
            -------
            datetime.datetime
                Fixed time in the requested zone.

            """
            return cls(2027, month, day, 9, tzinfo=clock.LONDON).astimezone(tz)

    monkeypatch.setattr(clock.datetime, "datetime", Frozen)
    assert clock.calculate_seconds_until(6, 9, 0, 7) == hours * 3600
