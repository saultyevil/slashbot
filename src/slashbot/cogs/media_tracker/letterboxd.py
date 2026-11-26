import datetime
import re

import disnake
from feedparser import FeedParserDict

from slashbot.database.database import DatabaseSQL, MediaAccount
from slashbot.database.models import WatchedMovieSQL

from .tracker import MediaTracker, convert_rating_to_stars, publication_dates


def letterboxd_tracker(db: DatabaseSQL) -> MediaTracker[WatchedMovieSQL]:
    """Configure the Letterboxd feed adapter."""
    return MediaTracker(
        service="letterboxd",
        feed_url_template="https://letterboxd.com/{}/rss/",
        get_accounts=db.get_letterboxd_accounts,
        get_publication_history=db.get_movie_publication_history,
        parse_entry=parse_movie,
        create_embed=create_movie_embed,
    )


def parse_movie(account: MediaAccount, entry: FeedParserDict) -> WatchedMovieSQL | None:
    """Read a diary entry for a supported film or TV show."""
    tmdb_id = entry.get("tmdb_movieid", entry.get("tmdb_tvid"))
    if tmdb_id is None:
        return None

    title = str(entry["letterboxd_filmtitle"]).strip()
    link = str(entry["link"]).strip()
    if not title or not link:
        msg = "Missing film title or URL"
        raise ValueError(msg)

    published_date, published_date_utc = publication_dates(entry)
    poster_match = re.search(r'src="([^"]+)"', str(entry.get("summary", "")))
    watched_date = entry.get("letterboxd_watcheddate")
    rating = entry.get("letterboxd_memberrating")
    return WatchedMovieSQL(
        user_id=account.user_id,
        username=account.username,
        title=title,
        film_year=int(entry["letterboxd_filmyear"]),
        user_rating=float(rating) if rating else None,
        published_date=published_date,
        published_date_utc=published_date_utc,
        watched_date=datetime.datetime.strptime(str(watched_date), "%Y-%m-%d") if watched_date else None,  # noqa: DTZ007
        tmdb_id=int(tmdb_id),
        url=link.replace(f"{account.username}/", ""),
        poster_url=poster_match.group(1) if poster_match else "",
    )


def create_movie_embed(movie: WatchedMovieSQL) -> disnake.Embed:
    """Render a watched movie for Discord."""
    embed = disnake.Embed(title=f"{movie.username.capitalize()} added a film", url=movie.url)
    embed.add_field(name="Film title", value=movie.title[:1024], inline=False)
    embed.add_field(name="Release year", value=movie.film_year, inline=False)
    if movie.watched_date:
        embed.add_field(name="Watched date", value=movie.watched_date.strftime("%d/%m/%Y"))
    embed.add_field(name="User rating", value=convert_rating_to_stars(movie.user_rating), inline=False)
    if movie.poster_url:
        embed.set_thumbnail(url=movie.poster_url)
    return embed
