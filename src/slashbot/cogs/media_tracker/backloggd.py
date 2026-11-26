import re

import disnake
from feedparser import FeedParserDict

from slashbot.database.database import DatabaseSQL, MediaAccount
from slashbot.database.models import LoggedGameSQL

from .tracker import MediaTracker, convert_rating_to_stars, publication_dates


def backloggd_tracker(db: DatabaseSQL) -> MediaTracker[LoggedGameSQL]:
    """Configure the Backloggd feed adapter."""
    return MediaTracker(
        service="backloggd",
        feed_url_template="https://backloggd.com/u/{}/reviews/rss/",
        get_accounts=db.get_backloggd_accounts,
        get_publication_history=db.get_game_publication_history,
        parse_entry=parse_game,
        create_embed=create_game_embed,
    )


def parse_game(account: MediaAccount, entry: FeedParserDict) -> LoggedGameSQL:
    """Read a game review and its release year from the feed."""
    match = re.match(r"^(.+?) \((\d{4})\)", str(entry["title"]))
    link = str(entry["link"]).strip()
    if not match or not link:
        msg = "Missing game title, release year, or URL"
        raise ValueError(msg)

    title, year = match.groups()
    published_date, published_date_utc = publication_dates(entry)
    rating = entry.get("backloggd_user_rating")
    return LoggedGameSQL(
        user_id=account.user_id,
        username=account.username,
        title=title,
        game_year=int(year),
        published_date=published_date,
        published_date_utc=published_date_utc,
        user_rating=float(rating) / 2 if rating else None,
        url=link,
        poster_url=str(entry.get("href", "")),
    )


def create_game_embed(game: LoggedGameSQL) -> disnake.Embed:
    """Render a logged game for Discord."""
    embed = disnake.Embed(title=f"{game.username.capitalize()} logged a game", url=game.url)
    embed.add_field(name="Game title", value=game.title[:1024], inline=False)
    embed.add_field(name="Release year", value=game.game_year, inline=False)
    if game.published_date:
        embed.add_field(name="Published date", value=game.published_date.strftime("%d/%m/%Y"))
    embed.add_field(name="User rating", value=convert_rating_to_stars(game.user_rating), inline=False)
    if game.poster_url:
        embed.set_thumbnail(url=game.poster_url)
    return embed
