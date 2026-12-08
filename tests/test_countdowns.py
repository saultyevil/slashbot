import asyncio
from datetime import UTC, date, datetime, time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import disnake
import pytest
from disnake.ext.commands import InteractionBot

from slashbot.cogs.countdowns import cog, setup
from slashbot.database import CountdownSQL, DatabaseSQL


@pytest.mark.asyncio
async def test_countdown_commands_register_separately(test_db: DatabaseSQL, monkeypatch: pytest.MonkeyPatch) -> None:
    """Register standalone commands and start the worker through cog setup."""
    settings = SimpleNamespace(cogs=SimpleNamespace(countdowns=SimpleNamespace(enabled=True)))
    monkeypatch.setattr("slashbot.cogs.countdowns.get_settings", lambda: settings)
    bot = InteractionBot()
    try:
        bot.db = test_db
        bot.use_markov_cache = False
        monkeypatch.setattr(bot, "wait_until_ready", AsyncMock())
        setup(bot)
        assert {command.name for command in bot.slash_commands} == {
            "create_countdown",
            "list_countdowns",
            "cancel_countdown",
        }
        assert [option.name for option in bot.get_slash_command("create_countdown").options] == [
            "title",
            "event_date",
            "posting_time",
            "timezone",
        ]
        await asyncio.sleep(0)
        assert bot.get_cog("Countdowns").check_countdowns.is_running()
    finally:
        bot.remove_cog("Countdowns")
        await bot.close()


@pytest.mark.asyncio
async def test_create_list_and_cancel_countdown(test_db: DatabaseSQL, monkeypatch: pytest.MonkeyPatch) -> None:
    """Persist the schedule, list it in its channel, and allow its creator to cancel it."""
    monkeypatch.setattr(cog, "utcnow", lambda: datetime(2027, 3, 27, tzinfo=UTC))
    countdowns = cog.Countdowns(SimpleNamespace(db=test_db))
    channel = Mock(spec=disnake.TextChannel, id=100)
    inter = SimpleNamespace(
        channel=channel,
        channel_id=channel.id,
        author=SimpleNamespace(id=200),
        app_permissions=disnake.Permissions(send_messages=True),
        response=SimpleNamespace(send_message=AsyncMock()),
    )

    await countdowns.create_countdown.callback(
        countdowns, inter, "Film release", "2027-03-30", "09:30", "Europe/London"
    )
    (saved,) = await test_db.get_countdowns()
    assert (saved.title, saved.creator_discord_id, saved.channel_id) == ("Film release", 200, 100)
    assert (saved.event_date, saved.posting_time, saved.timezone) == (date(2027, 3, 30), time(9, 30), "Europe/London")

    await countdowns.list_countdowns.callback(countdowns, inter)
    assert f"#{saved.id} · **Film release**" in inter.response.send_message.await_args.args[0]

    inter.channel_id += 1
    await countdowns.list_countdowns.callback(countdowns, inter)
    assert "no active countdowns" in inter.response.send_message.await_args.args[0]
    await countdowns.cancel_countdown.callback(countdowns, inter, saved.id)
    assert await test_db.get_countdowns()

    inter.channel_id = channel.id
    inter.author.id += 1
    await countdowns.cancel_countdown.callback(countdowns, inter, saved.id)
    assert await test_db.get_countdowns()

    inter.author.id = saved.creator_discord_id
    await countdowns.cancel_countdown.callback(countdowns, inter, saved.id)
    assert inter.response.send_message.await_args.args[0] == f"Cancelled countdown #{saved.id}."
    await countdowns.cancel_countdown.callback(countdowns, inter, saved.id)
    assert "no countdown with that ID" in inter.response.send_message.await_args.args[0]
    assert await test_db.get_countdowns() == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("schedule", "error"),
    [
        (("yesterday", "09:30", "UTC"), "YYYY-MM-DD"),
        (("2027-03-30", "24:30", "UTC"), "HH:MM"),
        (("2027-03-30", "09:30", "unknown"), "IANA time zone"),
        (("2027-03-26", "09:30", "UTC"), "already passed"),
    ],
)
async def test_create_countdown_rejects_invalid_schedule(
    test_db: DatabaseSQL, monkeypatch: pytest.MonkeyPatch, schedule: tuple[str, str, str], error: str
) -> None:
    """Reject invalid schedules without creating a countdown."""
    monkeypatch.setattr(cog, "utcnow", lambda: datetime(2027, 3, 27, tzinfo=UTC))
    countdowns = cog.Countdowns(SimpleNamespace(db=test_db))
    inter = SimpleNamespace(
        channel=Mock(spec=disnake.TextChannel),
        app_permissions=disnake.Permissions(send_messages=True),
        response=SimpleNamespace(send_message=AsyncMock()),
    )
    await countdowns.create_countdown.callback(countdowns, inter, "Film release", *schedule)
    assert error in inter.response.send_message.await_args.args[0]
    assert await test_db.get_countdowns() == []


@pytest.mark.asyncio
async def test_countdown_posts_on_local_days_and_finishes(
    test_db: DatabaseSQL, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Catch up after the DST jump, post once per date across reloads, and finish on event day."""
    channel = Mock(spec=disnake.TextChannel, id=100, send=AsyncMock())
    bot = SimpleNamespace(db=test_db, get_channel=Mock(return_value=channel))
    countdowns = cog.Countdowns(bot)
    now = datetime(2027, 3, 28, 0, 59, tzinfo=UTC)
    monkeypatch.setattr(cog, "utcnow", lambda: now)
    await test_db.upsert_row(
        CountdownSQL(
            creator_discord_id=200,
            channel_id=channel.id,
            title="Film release",
            event_date=date(2027, 3, 30),
            posting_time=time(1, 30),
            timezone="Europe/London",
        )
    )

    await countdowns.check_countdowns()
    channel.send.assert_not_awaited()
    now = datetime(2027, 3, 28, 1, 0, tzinfo=UTC)
    await countdowns.check_countdowns()
    assert channel.send.await_args.args[0] == "2 days until **Film release**."

    countdowns = cog.Countdowns(bot)
    await countdowns.check_countdowns()
    channel.send.assert_awaited_once()
    now = datetime(2027, 3, 29, 0, 30, tzinfo=UTC)
    await countdowns.check_countdowns()
    assert channel.send.await_args.args[0] == "1 day until **Film release**."

    now = datetime(2027, 3, 30, 0, 30, tzinfo=UTC)
    await countdowns.check_countdowns()
    assert channel.send.await_args.args[0] == "**Film release** is today!"
    assert await test_db.get_countdowns() == []


@pytest.mark.asyncio
async def test_countdown_retries_failed_send_and_expires_missed_events(
    test_db: DatabaseSQL, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Retry a transient Discord failure and discard events that have already passed."""
    now = datetime(2027, 3, 29, 9, tzinfo=UTC)
    monkeypatch.setattr(cog, "utcnow", lambda: now)
    channel = Mock(spec=disnake.TextChannel, id=100, send=AsyncMock(side_effect=[OSError("offline"), None]))
    bot = SimpleNamespace(
        db=test_db, get_channel=Mock(return_value=None), fetch_channel=AsyncMock(return_value=channel)
    )
    countdowns = cog.Countdowns(bot)
    for day in (28, 30):
        await test_db.upsert_row(
            CountdownSQL(
                creator_discord_id=200,
                channel_id=channel.id,
                title="Film release",
                event_date=date(2027, 3, day),
                posting_time=time(9),
                timezone="UTC",
            )
        )

    await countdowns.check_countdowns()
    (pending,) = await test_db.get_countdowns()
    assert pending.event_date == date(2027, 3, 30)
    assert pending.last_posted_date is None

    await countdowns.check_countdowns()
    (posted,) = await test_db.get_countdowns()
    assert posted.last_posted_date == now.date()
    assert channel.send.await_args.kwargs["allowed_mentions"].to_dict()["parse"] == []
