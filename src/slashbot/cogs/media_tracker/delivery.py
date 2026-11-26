from collections import defaultdict
from collections.abc import Iterable, Iterator

import aiohttp
import disnake
from sqlalchemy.exc import SQLAlchemyError

from slashbot.database.database import DatabaseSQL
from slashbot.database.models import MediaNotificationSQL
from slashbot.logger import Logger

MAX_MESSAGE_EMBEDS = 10
MAX_EMBED_CHARACTERS = 6000
UNKNOWN_MEMBER = 10007


def batch_embeds(embeds: Iterable[disnake.Embed]) -> Iterator[list[disnake.Embed]]:
    """Keep each Discord message within its embed limits and show repeated URLs."""
    batch: list[disnake.Embed] = []
    urls: set[str] = set()
    characters = 0
    for embed in embeds:
        if batch and (
            len(batch) == MAX_MESSAGE_EMBEDS or characters + len(embed) > MAX_EMBED_CHARACTERS or embed.url in urls
        ):
            yield batch
            batch, urls, characters = [], set(), 0
        batch.append(embed)
        characters += len(embed)
        if embed.url:
            urls.add(embed.url)
    if batch:
        yield batch


class MediaDelivery(Logger):
    """Send queued messages and acknowledge completed batches."""

    def __init__(self, bot: disnake.Client, db: DatabaseSQL) -> None:
        """Use the bot's Discord client and the shared database."""
        super().__init__(prepend_msg="[MediaTrackers.Delivery]")
        self.bot = bot
        self.db = db

    async def deliver(self, service: str, channel_ids: list[int]) -> None:
        """Retry pending messages independently for each channel and recipient."""
        try:
            pending = await self.db.get_pending_media_notifications(service, channel_ids)
        except SQLAlchemyError:
            self.log_exception("Could not load pending %s notifications", service)
            return

        channels: dict[int, dict[int, list[MediaNotificationSQL]]] = defaultdict(lambda: defaultdict(list))
        for message in pending:
            channels[message.channel_id][message.discord_id].append(message)

        for channel_id, recipients in channels.items():
            try:
                channel = self.bot.get_channel(channel_id) or await self.bot.fetch_channel(channel_id)
            except (aiohttp.ClientError, disnake.DiscordException, OSError):
                self.log_exception("Could not resolve %s notification channel %d", service, channel_id)
                continue
            if not isinstance(channel, disnake.TextChannel):
                self.log_error("Channel %d for %s notifications is not a server text channel", channel_id, service)
                continue
            for discord_id, messages in recipients.items():
                try:
                    await self._deliver_to_recipient(channel, discord_id, messages)
                except (aiohttp.ClientError, disnake.DiscordException, OSError, SQLAlchemyError):
                    self.log_exception(
                        "Could not deliver %s notifications to channel %d for %d", service, channel_id, discord_id
                    )

    async def _deliver_to_recipient(
        self, channel: disnake.TextChannel, discord_id: int, messages: list[MediaNotificationSQL]
    ) -> None:
        if channel.guild.get_member(discord_id) is None:
            try:
                await channel.guild.fetch_member(discord_id)
            except disnake.NotFound as exc:
                if exc.code != UNKNOWN_MEMBER:
                    raise
                await self.db.remove_media_notifications([message.id for message in messages])
                return

        for message in messages:
            await channel.send(embeds=[disnake.Embed.from_dict(embed) for embed in message.embeds])
            await self.db.remove_media_notifications([message.id])
            self.log_debug(
                "Delivered %s media entries to channel %d for %d", len(message.embeds), channel.id, discord_id
            )
