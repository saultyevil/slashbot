import datetime
from unittest.mock import AsyncMock, Mock, call

import disnake
import pytest

from slashbot.cogs.reminders.cog import Reminders
from slashbot.database import DatabaseSQL, ReminderSQL


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("content", "description", "links"),
    [
        ("https://youtu.be/video?t=30", None, ["https://youtu.be/video?t=30"]),
        (
            "Watch this video\nhttps://www.youtube.com/watch?v=video&t=30",
            "Watch this video",
            ["https://www.youtube.com/watch?v=video&t=30"],
        ),
        (
            "[Read the article](https://example.com/Article_(topic)) and review https://example.com/image.png.",
            "Read the article and review.",
            ["https://example.com/Article_(topic)", "https://example.com/image.png"],
        ),
        (
            "<https://example.com/no-preview> `run https://example.com/code` ||https://example.com/spoiler||",
            "<https://example.com/no-preview> `run https://example.com/code` ||https://example.com/spoiler||",
            [],
        ),
        (
            "https://example.com/?q=@everyone\nhttps://example.com/?q=@everyone",
            None,
            ["https://example.com/?q=@everyone"],
        ),
    ],
)
async def test_deliver_reminder_preview_links(content: str, description: str | None, links: list[str]) -> None:
    """Send preview links in the message content while preserving the reminder card and mentions.

    Parameters
    ----------
    content : str
        Stored reminder text.
    description : str or None
        Expected description in the reminder embed.
    links : list[str]
        Expected URLs in the message content.

    """
    cog = object.__new__(Reminders)
    cog.bot = Mock(spec=disnake.Client)
    cog.bot.get_user.return_value = Mock(mention="<@1>", display_avatar=Mock(url="https://example.com/avatar.png"))
    channel = cog.bot.get_channel.return_value = Mock(spec=disnake.TextChannel)
    due = datetime.datetime(2025, 1, 1, 12, 34, tzinfo=datetime.UTC)
    reminder = ReminderSQL(user_id=1, channel_id=2, date=due, content=content, tagged_users="<@3>, <@&4>")

    await cog._send_reminder(reminder)  # noqa: SLF001 - Inspect the reminder delivery payload.

    channel.send.assert_awaited_once()
    sent = channel.send.await_args
    assert sent.args[0].splitlines() == ["Here's your reminder, <@1>, <@3>, <@&4>", *links]
    assert sent.kwargs["allowed_mentions"].to_dict()["parse"] == ["users", "roles"]
    embed = sent.kwargs["embed"]
    assert embed.description == description
    assert embed.thumbnail.url == "https://example.com/avatar.png"
    assert "12:34:00 UTC" in embed.footer.text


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
    cog.bot = Mock(spec=disnake.Client)
    cog.bot.get_user.return_value = cog.bot.get_channel.return_value = None
    cog.db = AsyncMock()
    cog.log_exception = Mock()
    cog.log_debug = Mock()
    cog.bot.fetch_user.return_value = Mock(mention="@user")
    channel = cog.bot.fetch_channel.return_value = Mock(spec=disnake.TextChannel)
    channel.send.side_effect = [error, None]
    due = datetime.datetime(2025, 1, 1, 12, 34, tzinfo=datetime.UTC)
    cog.db.get_due_reminders.return_value = [ReminderSQL(id=i, date=due, content="x" * 1024) for i in (1, 2)]
    await Reminders.check_reminders.coro(cog)
    assert cog.db.mark_reminder_as_notified.await_args_list == ([call(1), call(2)] if permanent else [call(2)])
    embed = channel.send.await_args.kwargs["embed"]
    assert embed.description == "x" * 1024
    assert "12:34:00 UTC" in embed.footer.text


@pytest.mark.asyncio
@pytest.mark.parametrize("count", [0, 1, 3])
async def test_due_reminder_cycle(test_db: DatabaseSQL, count: int) -> None:
    """Deliver only due reminders in order using cached Discord objects.

    Parameters
    ----------
    test_db : DatabaseSQL
        Temporary SQLite database.
    count : int
        Number of due reminders in the first cycle.

    """
    cog = object.__new__(Reminders)
    cog.db = test_db
    cog.bot = Mock(spec=disnake.Client)
    cog.log_debug = Mock()
    cog.bot.get_user.return_value = Mock(mention="@user")
    channel = cog.bot.get_channel.return_value = Mock(spec=disnake.TextChannel)
    now = datetime.datetime.now(datetime.UTC)
    assert await test_db.get_due_reminders() == []
    for days in [*range(1, count + 1), -1]:
        await test_db.upsert_row(
            ReminderSQL(user_id=1, channel_id=2, date=now - datetime.timedelta(days=days), content=str(days))
        )

    await Reminders.check_reminders.coro(cog)
    await Reminders.check_reminders.coro(cog)
    assert [item.kwargs["embed"].description for item in channel.send.await_args_list] == [
        str(days) for days in range(count, 0, -1)
    ]
    cog.bot.fetch_user.assert_not_awaited()
    cog.bot.fetch_channel.assert_not_awaited()
    assert await test_db.get_due_reminders() == []
    assert [row.content for row in await test_db.get_all_reminders()] == ["-1"]
    assert len(await test_db.get_users_reminders(1, include_stale=True)) == count + 1
    assert await test_db.get_users_reminders(2) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("count", [1, 4])
async def test_private_reminder_pages(count: int) -> None:
    """Keep short tables and send full-length reminders in private follow-ups.

    Parameters
    ----------
    count : int
        Number of reminders to display.

    """
    cog = object.__new__(Reminders)
    cog.bot = Mock()
    cog.db = cog.bot.db = AsyncMock()
    inter = Mock(response=AsyncMock(), followup=AsyncMock())
    due = datetime.datetime(2027, 1, 1, 9, tzinfo=datetime.UTC)
    texts = [str(i) * (1024 if count > 1 else 10) for i in range(count)]
    cog.db.get_users_reminders.return_value = [ReminderSQL(date=due, content=text) for text in texts]
    await Reminders.show_reminders.callback(cog, inter)
    inter.response.send_message.assert_awaited_once()
    calls = [inter.response.send_message.await_args, *inter.followup.send.await_args_list]
    assert len(calls) == count
    for sent, text in zip(calls, texts, strict=True):
        assert sent.kwargs["ephemeral"] is True
        page = sent.args[0]
        assert len(page) <= 2000  # noqa: PLR2004 - Discord message limit
        assert text in page
        assert "09:00 01 January 2027 (UTC)" in page
        assert ("When" in page) == (count == 1)
