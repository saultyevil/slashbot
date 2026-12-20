import datetime
from unittest.mock import AsyncMock, Mock, call

import disnake
import pytest

from slashbot.cogs.reminders.cog import Reminders
from slashbot.database import ReminderSQL


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("error", "permanent"), [(TimeoutError(), False), (disnake.Forbidden(Mock(status=403), "denied"), True)]
)
async def test_delivery_continues_after_failure(error: Exception, *, permanent: bool) -> None:
    """Retry temporary failures and deliver the next full-length reminder.

    Parameters
    ----------
    error : Exception
        Failure on the first send.
    permanent : bool
        Whether the first reminder should be retired.

    """
    cog = object.__new__(Reminders)
    cog.bot = AsyncMock()
    cog.db = AsyncMock()
    cog.log_exception = Mock()
    cog.log_debug = Mock()
    cog.bot.fetch_user.return_value = Mock(mention="@user")
    channel = cog.bot.fetch_channel.return_value = Mock(spec=disnake.TextChannel)
    channel.send.side_effect = [error, None]
    due = datetime.datetime(2025, 1, 1, 12, 34, tzinfo=datetime.UTC)
    cog.db.get_all_reminders.return_value = [ReminderSQL(id=i, date=due, content="x" * 1024) for i in (1, 2)]
    await Reminders.check_reminders.coro(cog)
    assert cog.db.mark_reminder_as_notified.await_args_list == ([call(1), call(2)] if permanent else [call(2)])
    embed = channel.send.await_args.kwargs["embed"]
    assert embed.description == "x" * 1024
    assert "12:34:00 UTC" in embed.footer.text
