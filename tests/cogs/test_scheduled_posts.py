from unittest.mock import Mock, patch

import disnake
import pytest

from slashbot.cogs.scheduled_posts.cog import ScheduledPost, ScheduledPosts


@pytest.mark.asyncio
async def test_shared_deadline_and_failed_channel() -> None:
    """Keep both posts on this week's schedule after a channel fails."""
    cog = object.__new__(ScheduledPosts)
    cog.bot = Mock(spec=disnake.Client)
    cog.log_info = cog.log_exception = Mock()
    channel = Mock(spec=disnake.TextChannel)
    cog.bot.fetch_channel.side_effect = [TimeoutError(), channel, channel]
    cog.scheduled_posts = [
        ScheduledPost(title=text, message=text, day=0, hour=9, minute=0, channels=channels)
        for text, channels in [("first", [1, 2]), ("second", 2)]
    ]
    with (
        patch("slashbot.cogs.scheduled_posts.cog.calculate_seconds_until", side_effect=[0, 604800]) as delay,
        patch("slashbot.cogs.scheduled_posts.cog.asyncio.sleep") as sleep,
    ):
        await ScheduledPosts.post_loop.coro(cog)
    delay.assert_called_once()
    assert [item.args[0] for item in sleep.await_args_list] == [0, 0]
    assert [item.args[0] for item in channel.send.await_args_list] == ["first", "second"]
