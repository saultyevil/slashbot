import asyncio
from urllib.parse import quote

import feedparser
import httpx
from disnake.ext import tasks
from sqlalchemy.exc import SQLAlchemyError

from slashbot.bot.custom_bot import CustomInteractionBot
from slashbot.bot.custom_cog import CustomCog
from slashbot.database.database import MediaAccount, MediaEntry
from slashbot.database.models import MediaNotificationSQL
from slashbot.settings import get_settings

from .backloggd import backloggd_tracker
from .delivery import MediaDelivery, batch_embeds
from .letterboxd import letterboxd_tracker
from .tracker import MediaTracker, select_new_entries

DEBUG_CHANNEL_ID = 1117059319230382140
FEED_TIMEOUT_SECONDS = 15


class MediaTrackers(CustomCog):
    """Poll linked media feeds and deliver Discord notifications."""

    def __init__(self, bot: CustomInteractionBot) -> None:
        """Configure the tracked services and polling intervals."""
        super().__init__(bot)
        self.letterboxd = letterboxd_tracker(self.db)
        self.backloggd = backloggd_tracker(self.db)
        self.delivery = MediaDelivery(bot, self.db)
        interval = get_settings().cogs.media_tracker.update_interval
        self.check_for_new_watched_movies.change_interval(minutes=interval)
        self.check_for_new_logged_games.change_interval(minutes=interval)

    async def _run_tracker[T: MediaEntry](self, tracker: MediaTracker[T], configured_channels: list[int]) -> None:
        channel_ids = [DEBUG_CHANNEL_ID] if self.bot.reload else list(dict.fromkeys(configured_channels))
        try:
            accounts = await tracker.get_accounts()
        except SQLAlchemyError:
            self.log_exception("Could not load linked %s accounts", tracker.service)
            accounts = []

        if accounts:
            async with httpx.AsyncClient(
                timeout=FEED_TIMEOUT_SECONDS, follow_redirects=True, headers={"User-Agent": feedparser.USER_AGENT}
            ) as client:
                for account in accounts:
                    await self._poll_account(tracker, account, client, channel_ids)

        await self.delivery.deliver(tracker.service, channel_ids)

    async def _poll_account[T: MediaEntry](
        self,
        tracker: MediaTracker[T],
        account: MediaAccount,
        client: httpx.AsyncClient,
        channel_ids: list[int],
    ) -> None:
        """Fetch one account's feed, record new entries and queue notifications.

        Parameters
        ----------
        tracker : MediaTracker[T]
            The service adapter used to fetch and process the feed.
        account : MediaAccount
            The linked account whose feed to poll.
        client : httpx.AsyncClient
            The HTTP client shared by the current poll.
        channel_ids : list[int]
            The Discord channels to notify about new entries.

        """
        try:
            async with asyncio.timeout(FEED_TIMEOUT_SECONDS):
                response = await client.get(tracker.feed_url_template.format(quote(account.username, safe="")))
                response.raise_for_status()
        except (httpx.HTTPError, httpx.InvalidURL, TimeoutError) as exc:
            self.log_warning("Could not fetch %s feed for %s: %r", tracker.service, account.username, exc)
            return

        feed = await asyncio.to_thread(
            feedparser.parse,
            response.content,
            response_headers={
                "content-location": str(response.url),
                "content-type": response.headers.get("content-type", "application/rss+xml"),
            },
        )
        if feed.bozo:
            self.log_warning("Malformed %s feed for %s: %s", tracker.service, account.username, feed.bozo_exception)
            return

        entries = self._parse_entries(tracker, account, feed.entries)
        if not entries:
            return
        try:
            history = await tracker.get_publication_history(
                account, {(entry.published_date, entry.url) for entry in entries}
            )
            new_entries = select_new_entries(entries, history)
            if new_entries:
                notifications = (
                    self._queue_notifications(tracker, account, channel_ids, new_entries)
                    if history.latest and channel_ids
                    else []
                )
                await self.db.record_media_entries(new_entries, notifications)
                self.log_info(
                    "Stored %d entries and queued %d messages for %s account %s",
                    len(new_entries),
                    len(notifications),
                    tracker.service,
                    account.username,
                )
        except SQLAlchemyError:
            self.log_exception("Could not record %s entries for %s", tracker.service, account.username)

    def _parse_entries[T: MediaEntry](
        self, tracker: MediaTracker[T], account: MediaAccount, feed_entries: list[feedparser.FeedParserDict]
    ) -> list[T]:
        entries: list[T] = []
        for feed_entry in feed_entries:
            try:
                entry = tracker.parse_entry(account, feed_entry)
            except (KeyError, TypeError, ValueError, OverflowError) as exc:
                self.log_warning(
                    "Invalid %s entry %r for %s: %s", tracker.service, feed_entry.get("title"), account.username, exc
                )
            else:
                if entry is not None:
                    entries.append(entry)
        return entries

    @staticmethod
    def _queue_notifications[T: MediaEntry](
        tracker: MediaTracker[T], account: MediaAccount, channel_ids: list[int], entries: list[T]
    ) -> list[MediaNotificationSQL]:
        batches = [
            [embed.to_dict() for embed in batch]
            for batch in batch_embeds(tracker.create_embed(entry) for entry in entries)
        ]
        return [
            MediaNotificationSQL(
                service=tracker.service, channel_id=channel_id, discord_id=account.discord_id, embeds=batch
            )
            for channel_id in channel_ids
            for batch in batches
        ]

    @tasks.loop()
    async def check_for_new_watched_movies(self) -> None:
        """Poll Letterboxd and deliver film notifications."""
        await self._run_tracker(self.letterboxd, get_settings().cogs.media_tracker.letterboxd_channels)

    @tasks.loop()
    async def check_for_new_logged_games(self) -> None:
        """Poll Backloggd and deliver game notifications."""
        await self._run_tracker(self.backloggd, get_settings().cogs.media_tracker.backloggd_channels)

    @check_for_new_watched_movies.error
    @check_for_new_logged_games.error
    async def media_tracker_failed(self, exception: BaseException) -> None:
        """Log unexpected failures from either scheduled task."""
        self.log_exception("Media tracker task failed: %s", exception)
