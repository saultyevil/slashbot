import datetime
import math
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

import disnake
from feedparser import FeedParserDict

from slashbot.database.database import MediaAccount, MediaEntry, MediaPublicationHistory, PublicationKey


@dataclass(frozen=True)
class MediaTracker[T: MediaEntry]:
    """Feed, parsing and presentation for one media service."""

    service: str
    feed_url_template: str
    get_accounts: Callable[[], Awaitable[list[MediaAccount]]]
    get_publication_history: Callable[[MediaAccount, set[PublicationKey]], Awaitable[MediaPublicationHistory]]
    parse_entry: Callable[[MediaAccount, FeedParserDict], T | None]
    create_embed: Callable[[T], disnake.Embed]


def select_new_entries[T: MediaEntry](entries: list[T], history: MediaPublicationHistory) -> list[T]:
    """Apply the stored cutoff without changing feed order."""
    latest = history.latest
    use_utc = history.utc
    if not use_utc and latest & history.legacy_matches:
        # The feed supplies the original offsets for legacy entries it still contains.
        latest = {
            (entry.published_date_utc, entry.url)
            for entry in entries
            if entry.published_date_utc is not None and (entry.published_date, entry.url) in history.legacy_matches
        }
        use_utc = True

    cutoff = max((date for date, _ in latest), default=None)
    seen = set(latest)
    new_entries: list[T] = []
    for entry in entries:
        if (entry.published_date, entry.url) in history.legacy_matches:
            continue
        published = entry.published_date_utc if use_utc else entry.published_date
        if published is None or (cutoff is not None and published < cutoff):
            continue
        key = (published, entry.url)
        if key not in seen:
            new_entries.append(entry)
            seen.add(key)
    return new_entries


def publication_dates(entry: FeedParserDict) -> tuple[datetime.datetime, datetime.datetime]:
    """Read the feed's local publication timestamp and its UTC equivalent for SQLite."""
    published = datetime.datetime.strptime(str(entry["published"]), "%a, %d %b %Y %H:%M:%S %z")
    return published.replace(tzinfo=None), published.astimezone(datetime.UTC).replace(tzinfo=None)


def convert_rating_to_stars(rating: float | None) -> str:
    """Render a rating on a five-star scale."""
    if not rating or not math.isfinite(rating) or not 0 < rating <= 5:  # noqa: PLR2004
        return "Unrated"
    full_stars = int(rating)
    half_star = rating - full_stars >= 0.5  # noqa: PLR2004
    stars = "★" * full_stars
    if half_star:
        stars += "½"
    return stars
