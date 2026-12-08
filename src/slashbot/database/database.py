import datetime
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from sqlalchemy import delete, func, select, tuple_, update
from sqlalchemy.orm import InstrumentedAttribute

from slashbot.database.base_sql import BaseDatabaseSQL
from slashbot.database.models import (
    CountdownSQL,
    LoggedGameSQL,
    MediaNotificationSQL,
    ReminderSQL,
    UserSQL,
    WatchedMovieSQL,
)

type MediaEntry = WatchedMovieSQL | LoggedGameSQL
type PublicationKey = tuple[datetime.datetime, str]


@dataclass(frozen=True)
class MediaAccount:
    """A linked feed account and its Discord recipient."""

    user_id: int
    username: str
    discord_id: int


@dataclass(frozen=True)
class MediaPublicationHistory:
    """Latest stored timestamps and matching legacy entries for the current feed."""

    latest: set[PublicationKey]
    utc: bool
    legacy_matches: set[PublicationKey]


class DatabaseSQL(BaseDatabaseSQL):
    """Main database for storing user information."""

    async def get_countdowns(self, channel_id: int | None = None) -> list[CountdownSQL]:
        """Load running countdowns, optionally for one channel.

        Parameters
        ----------
        channel_id : int or None, optional
            Discord channel ID. None loads countdowns from all channels.

        Returns
        -------
        list[CountdownSQL]
            Matching countdowns ordered by event date, then by ID.

        """
        filters = () if channel_id is None else (CountdownSQL.channel_id == channel_id,)
        countdowns = await self.query(CountdownSQL, *filters)
        if countdowns is None:
            return []
        if isinstance(countdowns, CountdownSQL):
            return [countdowns]
        return sorted(countdowns, key=lambda countdown: (countdown.event_date, countdown.id))

    async def cancel_countdown(self, countdown_id: int, channel_id: int, creator_discord_id: int) -> bool:
        """Remove a countdown that belongs to the given channel and creator.

        Parameters
        ----------
        countdown_id : int
            Primary key of the countdown to remove.
        channel_id : int
            Discord channel where the cancellation was requested.
        creator_discord_id : int
            Discord user ID of the requester, who must own the countdown.

        Returns
        -------
        bool
            Whether a matching countdown was removed.

        """
        return await self.delete_row(
            CountdownSQL,
            CountdownSQL.id == countdown_id,
            CountdownSQL.channel_id == channel_id,
            CountdownSQL.creator_discord_id == creator_discord_id,
        )

    async def mark_countdown_posted(self, countdown_id: int, local_date: datetime.date) -> None:
        """Record a successful announcement on its local calendar date.

        Parameters
        ----------
        countdown_id : int
            Primary key of the countdown that posted.
        local_date : datetime.date
            Calendar date of the post in the countdown's time zone.

        """
        async with self._get_async_session() as session:
            await session.execute(
                update(CountdownSQL).where(CountdownSQL.id == countdown_id).values(last_posted_date=local_date)
            )
            await session.commit()

    async def delete_reminder(self, reminder_id: int) -> None:
        """Delete a reminder from the database using delete_row.

        Parameters
        ----------
        reminder_id : int
            The ID of the reminder to delete.

        """
        reminders = await self.query(ReminderSQL, ReminderSQL.id == reminder_id)
        if reminders:
            await self.delete_row(reminders)

    async def get_all_reminders(self, *, include_stale: bool = False) -> list[ReminderSQL]:
        """Get all reminders in the database using query.

        Parameters
        ----------
        include_stale : bool, optional
            Whether to include stale reminders. By default, only non-stale reminders are retrieved.

        Returns
        -------
        list[ReminderSQL]
            A list of reminders.

        """
        if include_stale:
            return await self.query(ReminderSQL)
        return await self.query(ReminderSQL, ReminderSQL.notified == False)  # noqa: E712

    async def get_reminder(self, reminder_id: int) -> ReminderSQL | None:
        """Get a reminder from the database using query.

        Parameters
        ----------
        reminder_id : int
            The ID of the reminder to get.

        Returns
        -------
        ReminderSQL | None
            The retrieved reminder, or None if not found.

        """
        reminders = await self.query(ReminderSQL, ReminderSQL.id == reminder_id)
        return reminders if reminders else None

    async def get_users_reminders(self, discord_id: int, *, include_stale: bool = False) -> list[ReminderSQL]:
        """Get the active reminders for a user using query.

        Parameters
        ----------
        discord_id : int
            The Discord ID of the user.
        include_stale : bool, optional
            Whether to include stale reminders. By default, only non-stale reminders are retrieved.

        Returns
        -------
        list[ReminderSQL]
            A list of reminders for the user.

        """
        if include_stale:
            return await self.query(ReminderSQL, ReminderSQL.user_id == discord_id)
        return await self.query(ReminderSQL, ReminderSQL.notified == False, ReminderSQL.user_id == discord_id)  # noqa: E712

    async def mark_reminder_as_notified(self, reminder_id: int) -> None:
        """Update the "notified" column for a reminder using update_row.

        Parameters
        ----------
        reminder_id : int
            The ID of the reminder to mark as notified.

        """
        reminder = await self.query(ReminderSQL, ReminderSQL.id == reminder_id)
        if not reminder:
            msg = f"No reminder with ID {reminder_id}"
            raise ValueError(msg)
        if not isinstance(reminder, ReminderSQL):
            msg = "Internal error: query returned a row from the wrong table"
            raise TypeError(msg)
        reminder.notified = True
        await self.upsert_row(reminder)

    async def update_user(self, lookup_field: str, lookup_value: Any, field: str, value: Any) -> UserSQL:
        """Update a field for a user, looked up by any field.

        Parameters
        ----------
        lookup_field : str
            The field to look up the user by: id, discord_id, username"
        lookup_value : Any
            The value to look up the user by.
        field : str
            The field to update.
        value : Any
            The new value to set.

        Returns
        -------
        UserSQL
            The updated user.

        """
        if field not in UserSQL.__table__.columns:
            msg = f"{field} is not a valid attribute for a user"
            raise ValueError(msg)
        if lookup_field not in UserSQL.__table__.columns:
            msg = f"{lookup_field} is not a valid lookup attribute for a user"
            raise ValueError(msg)
        user = await self.query(UserSQL, getattr(UserSQL, lookup_field) == lookup_value)
        if not user:
            msg = f"No user in database with {lookup_field}={lookup_value}"
            raise ValueError(msg)
        if not isinstance(user, UserSQL):
            msg = f"User is not the correct SQL type: {type(user)}"
            raise TypeError(msg)
        setattr(user, field, value)
        user = await self.upsert_row(user)
        return user

    async def get_user(self, field: str, value: Any) -> UserSQL | None:
        """Get a user by any field using query.

        Parameters
        ----------
        field : str
            The field to look up the user by.
        value : Any
            The value to look up the user by.

        Returns
        -------
        UserSQL | None
            The retrieved user, or None if not found.

        """
        if field not in ["id", "discord_id", "username", "letterboxd_username", "backloggd_username"]:
            msg = f"{field} is not a valid query field for a user"
            raise ValueError(msg)
        user = await self.query(UserSQL, getattr(UserSQL, field) == value)
        return user if user else None

    async def get_backloggd_accounts(self) -> list[MediaAccount]:
        """Find linked Backloggd accounts."""
        return await self._get_media_accounts(UserSQL.backloggd_username)

    async def get_letterboxd_accounts(self) -> list[MediaAccount]:
        """Find linked Letterboxd accounts."""
        return await self._get_media_accounts(UserSQL.letterboxd_username)

    async def _get_media_accounts(self, account_field: InstrumentedAttribute[str]) -> list[MediaAccount]:
        async with self._get_async_session() as session:
            rows = await session.execute(
                select(UserSQL.id, account_field, UserSQL.discord_id).where(account_field != "").order_by(UserSQL.id)
            )
            return [MediaAccount(user_id, username, discord_id) for user_id, username, discord_id in rows]

    async def get_movie_publication_history(
        self, account: MediaAccount, feed_keys: set[PublicationKey]
    ) -> MediaPublicationHistory:
        """Return the stored publication cutoff for a Letterboxd account."""
        return await self._get_media_publication_history(WatchedMovieSQL, account, feed_keys)

    async def get_game_publication_history(
        self, account: MediaAccount, feed_keys: set[PublicationKey]
    ) -> MediaPublicationHistory:
        """Return the stored publication cutoff for a Backloggd account."""
        return await self._get_media_publication_history(LoggedGameSQL, account, feed_keys)

    async def _get_media_publication_history(
        self,
        model: type[WatchedMovieSQL] | type[LoggedGameSQL],
        account: MediaAccount,
        feed_keys: set[PublicationKey],
    ) -> MediaPublicationHistory:
        """Use UTC rows when present and identify known legacy entries in the feed."""
        entries = select(model.published_date, model.url).where(
            model.user_id == account.user_id, model.username == account.username
        )
        async with self._get_async_session() as session:
            for utc, date_column in ((True, model.published_date_utc), (False, model.published_date)):
                latest_date = entries.with_only_columns(func.max(date_column)).correlate(None).scalar_subquery()
                rows = await session.execute(
                    entries.with_only_columns(date_column, model.url).where(date_column == latest_date)
                )
                latest = {(published_date, url) for published_date, url in rows if published_date is not None}
                if not latest:
                    continue
                if not feed_keys:
                    return MediaPublicationHistory(latest, utc=utc, legacy_matches=set())
                rows = await session.execute(
                    entries.where(
                        model.published_date_utc.is_(None), tuple_(model.published_date, model.url).in_(feed_keys)
                    )
                )
                return MediaPublicationHistory(latest, utc=utc, legacy_matches=set(rows.tuples()))
        return MediaPublicationHistory(set(), utc=True, legacy_matches=set())

    async def record_media_entries(
        self, entries: Sequence[MediaEntry], notifications: list[MediaNotificationSQL]
    ) -> None:
        """Commit discovered entries and their pending notifications together."""
        async with self._get_async_session() as session, session.begin():
            session.add_all(entries)
            session.add_all(notifications)

    async def get_pending_media_notifications(self, service: str, channel_ids: list[int]) -> list[MediaNotificationSQL]:
        """Load pending messages for the run's channels in insertion order."""
        async with self._get_async_session() as session:
            return list(
                await session.scalars(
                    select(MediaNotificationSQL)
                    .where(MediaNotificationSQL.service == service, MediaNotificationSQL.channel_id.in_(channel_ids))
                    .order_by(MediaNotificationSQL.id)
                )
            )

    async def remove_media_notifications(self, notification_ids: list[int]) -> None:
        """Remove messages after delivery or when the recipient is ineligible."""
        async with self._get_async_session() as session, session.begin():
            await session.execute(delete(MediaNotificationSQL).where(MediaNotificationSQL.id.in_(notification_ids)))
