import datetime
import re

import aiohttp
import dateparser
import disnake
from disnake.ext import commands, tasks
from prettytable import PrettyTable

from slashbot.bot.custom_bot import CustomInteractionBot
from slashbot.bot.custom_cog import CustomCog
from slashbot.bot.custom_command import slash_command_with_cooldown
from slashbot.convertors import get_user_reminders
from slashbot.database import ReminderSQL, UserSQL
from slashbot.messages import split_text_into_chunks
from slashbot.settings import get_settings

_HTTP_URL = r"https?://(?:[^\s<>()`|]|\([^\s<>()`|]*\))+"
_REMINDER_LINK_RE = re.compile(
    r"(?P<protected>```[\s\S]*?```|`[^`\n]*`|\|\|[\s\S]*?\|\||<https?://[^\s<>]+>)"
    rf"|\[(?P<label>[^\]\n]+)\]\((?P<masked_url>{_HTTP_URL})\)"
    rf"|[ \t]?(?<![\w/])(?P<url>{_HTTP_URL})",
    re.IGNORECASE,
)


def _extract_preview_links(content: str) -> tuple[str, list[str]]:
    """Move previewable links out of the reminder text.

    Parameters
    ----------
    content : str
        Stored reminder text, which may contain Discord Markdown.

    Returns
    -------
    tuple[str, list[str]]
        Display text and distinct URLs in their original order.

    """
    urls: dict[str, None] = {}

    def replace_link(match: re.Match[str]) -> str:
        """Keep protected text and labels, and collect URLs for Discord to preview.

        Parameters
        ----------
        match : re.Match[str]
            Protected text, a labelled link or a bare URL.

        Returns
        -------
        str
            Text retained in the reminder embed.

        """
        if protected := match["protected"]:
            return protected
        if masked_url := match["masked_url"]:
            urls[masked_url] = None
            return match["label"]
        raw_url = match["url"]
        url = raw_url.rstrip(".,!?;:")
        urls[url] = None
        return raw_url[len(url) :]

    description = _REMINDER_LINK_RE.sub(replace_link, content)
    return (description.strip() if urls else description), list(urls)


class Reminders(CustomCog):
    """Commands to set up reminders."""

    def __init__(self, bot: CustomInteractionBot) -> None:
        """Initialise the cog.

        Parameters
        ----------
        bot: CustomInteractionBot
            The bot object.

        """
        super().__init__(bot)
        self.check_reminders.change_interval(seconds=get_settings().cogs.reminders.check_period)

    # Private methods ----------------------------------------------------------

    @staticmethod
    def convert_user_requested_time_to_datetime(user_input: str) -> datetime.datetime:
        """Parse a reminder time using London time unless a zone is supplied.

        Parameters
        ----------
        user_input : str
            A string to say when to set the reminder for.

        Returns
        -------
        datetime.datetime
            Timezone-aware reminder time.

        Raises
        ------
        ValueError
            If the time cannot be parsed.

        """
        parsed_date = dateparser.parse(
            user_input, settings={"TIMEZONE": "Europe/London", "RETURN_AS_TIMEZONE_AWARE": True}
        )
        if not parsed_date:
            msg = f"Unable to parse date {user_input}"
            raise ValueError(msg)
        return parsed_date

    async def replace_mentions_with_display_names(self, guild: disnake.Guild | None, sentence: str) -> tuple[str, str]:
        """Replace mentions from a post with the corresponding name.

        Parameters
        ----------
        guild: disnake.Guild
            The guild the reminder is being set in
        sentence: str
            The sentence to remove mentions from.

        Returns
        -------
        mentions_str: str
            A string containing the original user and role mentions found in
            the sentence.
        modified_sentence: str
            The sentence with user and role mentions replaced by names.

        """
        mentions = []
        modified_sentence = sentence

        # Replace user mentions
        user_mentions = re.findall(r"<@!?(\d+)>", sentence)
        for mention in user_mentions:
            mentions.append(f"<@!{mention}>")
            try:
                if mention.startswith(str(self.bot.user.id)):
                    name = self.bot.user.display_name
                else:
                    user = await self.bot.fetch_user(int(mention))
                    name = user.display_name
            except disnake.errors.HTTPException:
                continue

            modified_sentence = modified_sentence.replace(f"<@!{mention}>", f"@{name}")
            modified_sentence = modified_sentence.replace(f"<@{mention}>", f"@{name}")

        # Replace role mentions in a guild, if we are in one
        if guild:
            role_mentions = re.findall(r"<@&(\d+)>", sentence)
            for mention in role_mentions:
                mentions.append(f"<@&{mention}>")
                role = guild.get_role(int(mention))
                if not role:
                    continue
                try:
                    name = role.name
                except AttributeError:
                    continue
                modified_sentence = modified_sentence.replace(f"<@&{mention}>", f"@{name}")

        mentions_str = ", ".join(mentions)
        return mentions_str, modified_sentence

    # Tasks --------------------------------------------------------------------

    @tasks.loop()
    async def check_reminders(self) -> None:
        """Deliver pending reminders in due order and retry temporary failures next cycle."""
        reminders = await self.db.get_due_reminders()
        sent = 0
        for reminder in reminders:
            try:
                await self._send_reminder(reminder)
            except (disnake.NotFound, disnake.Forbidden, TypeError):
                self.log_exception("Cannot reach recipient or channel for reminder %s", reminder.id)
                await self.db.mark_reminder_as_notified(reminder.id)
                continue
            except (disnake.HTTPException, aiohttp.ClientError, OSError):
                self.log_exception("Will retry reminder %s next cycle", reminder.id)
                continue
            await self.db.mark_reminder_as_notified(reminder.id)
            sent += 1

        self.log_debug("Reminder cycle complete: due=%d sent=%d", len(reminders), sent)

    async def _send_reminder(self, reminder: ReminderSQL) -> None:
        """Send one reminder to its original channel with preview links in the message body.

        Parameters
        ----------
        reminder : ReminderSQL
            Due reminder with a UTC timestamp.

        Raises
        ------
        disnake.HTTPException
            If Discord rejects the lookup or delivery.
        aiohttp.ClientError, OSError
            If a network operation fails.
        TypeError
            If the channel cannot receive messages.

        """
        user = self.bot.get_user(reminder.user_id) or await self.bot.fetch_user(reminder.user_id)
        channel = self.bot.get_channel(reminder.channel_id) or await self.bot.fetch_channel(reminder.channel_id)
        if not isinstance(channel, disnake.abc.Messageable):
            msg = "Reminder channel cannot receive messages"
            raise TypeError(msg)
        description, links = _extract_preview_links(reminder.content)
        embed = disnake.Embed(description=description or None, color=disnake.Color.default())
        embed.set_thumbnail(url=user.display_avatar.url)
        date = reminder.date.replace(tzinfo=datetime.UTC)
        embed.set_footer(text=f"Reminder date: {date:%d/%m/%Y %H:%M:%S %Z}")
        mentions = user.mention
        if reminder.tagged_users:
            mentions += f", {reminder.tagged_users}"
        message = "\n".join([f"Here's your reminder, {mentions}", *links])
        await channel.send(message, embed=embed, allowed_mentions=disnake.AllowedMentions(everyone=False))

    @check_reminders.error
    async def check_reminders_error(self, exception: BaseException) -> None:
        """Log an unexpected reminder worker failure."""
        self.log_error("Reminder worker stopped unexpectedly: %s", exception)

    # Commands -----------------------------------------------------------------

    @slash_command_with_cooldown(name="set_reminder", description="Set a reminder for later.")
    async def set_reminder(
        self,
        inter: disnake.ApplicationCommandInteraction,
        when: str = commands.Param(
            description="Timestamp for when you want to be reminded (UK time zone unless otherwise specified)",
        ),
        reminder_content: str = commands.Param(name="reminder", description="Your reminder", max_length=1024),
    ) -> None:
        """Set a reminder.

        Parameters
        ----------
        inter: disnake.ApplicationCommandInteraction
            The interaction object for the command.
        when: str
            The time stamp for when to be reminded.
        reminder_content: str
            The reminder to set.

        """
        try:
            reminder_date = self.convert_user_requested_time_to_datetime(when)
        except ValueError:
            await inter.response.send_message(f'Unable to understand timestamp "{when}"', ephemeral=True)
            return
        now = datetime.datetime.now(datetime.UTC)
        if reminder_date < now:
            date_string = reminder_date.strftime(r"%H:%M UTC%z %d %B %Y")
            await inter.response.send_message(f"{date_string} is in the past.", ephemeral=True)
            return
        reminder_date = reminder_date.replace(microsecond=0)
        self.log_debug("Reminder date %s in UTC is %s", reminder_date, reminder_date.astimezone(datetime.UTC))

        tagged_users, reminder_content = await self.replace_mentions_with_display_names(inter.guild, reminder_content)

        await self.db.upsert_row(
            ReminderSQL(
                user_id=inter.author.id,
                channel_id=inter.channel.id,
                date=reminder_date.astimezone(datetime.UTC),
                content=reminder_content,
                tagged_users=tagged_users if tagged_users else None,
            )
        )

        response = reminder_date.strftime(r"%d/%m/%Y %H:%M:%S %Z")
        await inter.response.send_message(f"Your reminder has been set for {response}.", ephemeral=True)

    @slash_command_with_cooldown(name="forget_reminder", description="Forget one of your reminders.")
    async def forget_reminder(
        self,
        inter: disnake.ApplicationCommandInteraction,
        reminder: str = commands.Param(
            autocomplete=get_user_reminders,
            description="The reminder you want to forget.",
        ),
    ) -> None:
        """Clear a reminder or all of a user's reminders.

        Parameters
        ----------
        inter: disnake.ApplicationCommandInteraction
            The interaction object for the command.
        reminder: str
            The reminder to forget

        """
        reminder_to_remove = list(
            filter(
                lambda r: f"{r.date}: {r.content}" == reminder,
                await self.db.get_users_reminders(inter.author.id),
            ),
        )
        if not reminder_to_remove:
            self.log_error("Failed to find reminder (%s) in auto-completion field", reminder)
            await inter.response.send_message("Something went wrong with finding the reminder.", ephemeral=True)
            return
        try:
            reminder_to_remove = reminder_to_remove[0]
        except IndexError:
            self.log_exception("Failed to index of reminder when trying to delete it from the database")
            await inter.response.send_message("Something went wrong with finding the reminder.", ephemeral=True)
            return
        await self.db.delete_reminder(reminder_to_remove.id)

        await inter.response.send_message("Your reminder has been removed.", ephemeral=True)

    @slash_command_with_cooldown(name="show_reminders", description="View your reminders.")
    async def show_reminders(self, inter: disnake.ApplicationCommandInteraction) -> None:
        """Show the user their reminders in private, size-limited pages.

        Parameters
        ----------
        inter : disnake.ApplicationCommandInteraction
            Interaction requesting the reminder list.

        """
        user = await self.db.get_user("discord_id", inter.author.id)
        if not user:
            user = await self.db.upsert_row(
                UserSQL(
                    discord_id=inter.author.id,
                    username=inter.author.name,
                )
            )
        reminders = await self.bot.db.get_users_reminders(inter.author.id)
        if not reminders:
            await inter.response.send_message("You don't have any reminders.", ephemeral=True)
            return
        pages = self._reminder_pages(reminders)
        await inter.response.send_message(pages[0], ephemeral=True)
        for page in pages[1:]:
            await inter.followup.send(page, ephemeral=True)

    @staticmethod
    def _reminder_pages(reminders: list[ReminderSQL]) -> list[str]:
        """Keep short tables intact and group longer lists into dated entries.

        Parameters
        ----------
        reminders : list[ReminderSQL]
            Pending reminders in delivery order.

        Returns
        -------
        list[str]
            Private response bodies including the count and current UTC time.

        """
        limit = min(get_settings().discord.max_chars, 2000)
        noun = "reminder" if len(reminders) == 1 else "reminders"
        prefix = f"You have {len(reminders)} {noun} set.\n```\n"
        now = datetime.datetime.now(datetime.UTC)
        suffix = f"\n```\nCurrent UTC time: {now:%H:%M %d %B %Y}"
        rows = [(f"{item.date:%H:%M %d %B %Y} (UTC)", item.content.replace("`", "`\u200b")) for item in reminders]
        table = PrettyTable(["When", "Reminder"])
        table.align = "r"
        table.max_width["Reminder"] = 75
        table.add_rows(rows)
        rendered = prefix + table.get_string() + suffix
        if len(rendered) <= limit:
            return [rendered]

        pages = []
        body = ""
        for date, content in rows:
            budget = limit - len(prefix + date + "\n" + suffix)
            for chunk in split_text_into_chunks(content, max(budget, 1)) or [""]:
                entry = f"{date}\n{chunk}"
                if body and len(prefix + body + "\n\n" + entry + suffix) > limit:
                    pages.append(prefix + body + suffix)
                    body = ""
                body = f"{body}\n\n{entry}" if body else entry
        pages.append(prefix + body + suffix)
        return pages
