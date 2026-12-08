from datetime import date, time
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import aiohttp
import disnake
from disnake.ext import commands, tasks
from disnake.utils import escape_markdown, utcnow
from sqlalchemy.exc import SQLAlchemyError

from slashbot.bot.custom_cog import CustomCog
from slashbot.bot.custom_command import slash_command_with_cooldown
from slashbot.database import CountdownSQL
from slashbot.messages import split_text_into_chunks


class Countdowns(CustomCog):
    """Manage daily countdown announcements."""

    @slash_command_with_cooldown(name="create_countdown", description="Create a daily countdown in this channel.")
    async def create_countdown(
        self,
        inter: disnake.ApplicationCommandInteraction,
        title: str = commands.Param(description="Event name", max_length=128),
        event_date: str = commands.Param(description="Event date in YYYY-MM-DD format"),
        posting_time: str = commands.Param(description="Local posting time in HH:MM format"),
        timezone: str = commands.Param(description="IANA time zone, such as Europe/London", max_length=64),
    ) -> None:
        """Create a countdown in the current channel.

        Parameters
        ----------
        inter : disnake.ApplicationCommandInteraction
            Interaction that supplies the creator and destination channel.
        title : str
            Event name to display in announcements.
        event_date : str
            Local event date in YYYY-MM-DD format.
        posting_time : str
            Daily local posting time in 24-hour HH:MM format.
        timezone : str
            IANA time zone for the event date and posting time.

        """
        try:
            countdown = self._new_countdown(inter, title, event_date, posting_time, timezone)
        except (TypeError, ValueError) as exc:
            await inter.response.send_message(str(exc), ephemeral=True)
            return

        await self.db.upsert_row(countdown)
        await inter.response.send_message(
            f"Countdown #{countdown.id} for **{escape_markdown(countdown.title)}** ends on {countdown.event_date:%d %b %Y}. "
            f"Announcements post here each day at {countdown.posting_time:%H:%M} ({countdown.timezone}).",
            ephemeral=True,
            allowed_mentions=disnake.AllowedMentions.none(),
        )

    @staticmethod
    def _new_countdown(
        inter: disnake.ApplicationCommandInteraction, title: str, event_date: str, posting_time: str, timezone: str
    ) -> CountdownSQL:
        """Validate the interaction and build a countdown record.

        Parameters
        ----------
        inter : disnake.ApplicationCommandInteraction
            Interaction that supplies the creator, channel, and bot permissions.
        title : str
            Event name to normalize and store.
        event_date : str
            Local event date in YYYY-MM-DD format.
        posting_time : str
            Daily local posting time in 24-hour HH:MM format.
        timezone : str
            IANA time zone for the schedule.

        Returns
        -------
        CountdownSQL
            Validated countdown record ready to persist.

        Raises
        ------
        TypeError
            If the destination is neither a server text channel nor a thread.
        ValueError
            If the bot cannot post in the channel or the event details are invalid.

        """
        channel = inter.channel
        if not isinstance(channel, disnake.TextChannel | disnake.Thread):
            msg = "Create countdowns in a server text channel or thread."
            raise TypeError(msg)
        can_send = (
            inter.app_permissions.send_messages_in_threads
            if isinstance(channel, disnake.Thread)
            else inter.app_permissions.send_messages
        )
        if not can_send:
            msg = "I need permission to send messages in this channel."
            raise ValueError(msg)

        title = " ".join(title.split())
        if not title:
            msg = "Enter a name for the event."
            raise ValueError(msg)

        date_error = "Enter the event date in YYYY-MM-DD format."
        try:
            target_date = date.fromisoformat(event_date)
        except ValueError as exc:
            raise ValueError(date_error) from exc
        if target_date.isoformat() != event_date:
            raise ValueError(date_error)

        time_error = "Enter the posting time in 24-hour HH:MM format."
        try:
            local_time = time.fromisoformat(posting_time)
        except ValueError as exc:
            raise ValueError(time_error) from exc
        if local_time.isoformat(timespec="minutes") != posting_time:
            raise ValueError(time_error)

        try:
            zone = ZoneInfo(timezone)
        except (ValueError, ZoneInfoNotFoundError) as exc:
            msg = "Enter an IANA time zone such as Europe/London or UTC."
            raise ValueError(msg) from exc

        if target_date < utcnow().astimezone(zone).date():
            msg = "The event date has already passed in that time zone."
            raise ValueError(msg)

        return CountdownSQL(
            creator_discord_id=inter.author.id,
            channel_id=channel.id,
            title=title,
            event_date=target_date,
            posting_time=local_time,
            timezone=timezone,
        )

    @slash_command_with_cooldown(name="list_countdowns", description="List active countdowns in this channel.")
    async def list_countdowns(self, inter: disnake.ApplicationCommandInteraction) -> None:
        """List active countdowns in the current channel.

        Parameters
        ----------
        inter : disnake.ApplicationCommandInteraction
            Interaction that supplies the channel and receives the private list.

        """
        countdowns = await self.db.get_countdowns(inter.channel_id) if inter.channel_id is not None else []
        if not countdowns:
            await inter.response.send_message("There are no active countdowns in this channel.", ephemeral=True)
            return

        lines = [
            f"#{countdown.id} · **{escape_markdown(countdown.title)}** · {countdown.event_date:%d %b %Y}"
            f" · {countdown.posting_time:%H:%M} ({countdown.timezone})"
            for countdown in countdowns
        ]
        first, *rest = split_text_into_chunks("\n".join(lines), 2000)
        mentions = disnake.AllowedMentions.none()
        await inter.response.send_message(first, ephemeral=True, allowed_mentions=mentions)
        for chunk in rest:
            await inter.followup.send(chunk, ephemeral=True, allowed_mentions=mentions)

    @slash_command_with_cooldown(name="cancel_countdown", description="Cancel a countdown you created in this channel.")
    async def cancel_countdown(
        self,
        inter: disnake.ApplicationCommandInteraction,
        countdown_id: int = commands.Param(description="Countdown ID from /list_countdowns", min_value=1),
    ) -> None:
        """Cancel a countdown created by the requester in the current channel.

        Parameters
        ----------
        inter : disnake.ApplicationCommandInteraction
            Interaction that supplies the requester and channel.
        countdown_id : int
            ID shown by the list command.

        """
        cancelled = inter.channel_id is not None and await self.db.cancel_countdown(
            countdown_id, inter.channel_id, inter.author.id
        )
        response = (
            f"Cancelled countdown #{countdown_id}."
            if cancelled
            else "You have no countdown with that ID in this channel."
        )
        await inter.response.send_message(response, ephemeral=True)

    @tasks.loop(minutes=1)
    async def check_countdowns(self) -> None:
        """Check for due countdowns and post to their channels."""
        try:
            countdowns = await self.db.get_countdowns()
        except SQLAlchemyError:
            self.log_exception("Could not load active countdowns")
            return

        for countdown in countdowns:
            try:
                await self._post_countdown_if_due(countdown)
            except (aiohttp.ClientError, disnake.DiscordException, OSError, SQLAlchemyError, ZoneInfoNotFoundError):
                self.log_exception("Could not process countdown %d", countdown.id)

    async def _post_countdown_if_due(self, countdown: CountdownSQL) -> None:
        """Post a due announcement or remove a countdown whose event has passed.

        Parameters
        ----------
        countdown : CountdownSQL
            Active schedule with its last successful announcement date.

        """
        now = utcnow().astimezone(ZoneInfo(countdown.timezone))
        today = now.date()
        days_remaining = (countdown.event_date - today).days
        if days_remaining < 0:
            await self.db.delete_row(countdown)
            return
        if countdown.last_posted_date == today or now.time() < countdown.posting_time:
            return

        channel = self.bot.get_channel(countdown.channel_id) or await self.bot.fetch_channel(countdown.channel_id)
        if not isinstance(channel, disnake.TextChannel | disnake.Thread):
            self.log_warning("Countdown %d has an unsupported channel %d", countdown.id, countdown.channel_id)
            return

        title = escape_markdown(countdown.title)
        if days_remaining == 0:
            message = f"**{title}** is today!"
        else:
            day_label = "day" if days_remaining == 1 else "days"
            message = f"{days_remaining} {day_label} until **{title}**."
        await channel.send(message, allowed_mentions=disnake.AllowedMentions.none())

        if days_remaining == 0:
            await self.db.delete_row(countdown)
        else:
            await self.db.mark_countdown_posted(countdown.id, today)
