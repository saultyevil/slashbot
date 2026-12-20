import datetime
from html import escape
from typing import Any
from unittest.mock import AsyncMock, Mock

import disnake
import httpx
import pytest
from sqlalchemy import select, text, update

from slashbot.cogs.media_tracker.cog import MediaTrackers
from slashbot.cogs.media_tracker.delivery import batch_embeds
from slashbot.database import DatabaseSQL, LoggedGameSQL, UserSQL, WatchedMovieSQL

type FeedResponses = dict[str, str | httpx.RequestError | TimeoutError]


@pytest.fixture
def feeds(monkeypatch: pytest.MonkeyPatch) -> FeedResponses:
    """Provide HTTP feeds without accessing either service."""
    responses: FeedResponses = {}
    async_client = httpx.AsyncClient

    def serve_feed(request: httpx.Request) -> httpx.Response:
        """Return the configured feed or raise its configured failure.

        Parameters
        ----------
        request : httpx.Request
            The request whose URL path selects the configured result.

        Returns
        -------
        httpx.Response
            The response containing the feed XML.

        Raises
        ------
        httpx.RequestError or TimeoutError
            The configured failure for the requested feed.

        """
        content = responses[request.url.path]
        if isinstance(content, httpx.RequestError | TimeoutError):
            raise content
        return httpx.Response(200, text=content, headers={"content-type": "application/rss+xml"})

    def make_client(**kwargs: Any) -> httpx.AsyncClient:
        return async_client(transport=httpx.MockTransport(serve_feed), **kwargs)

    monkeypatch.setattr("slashbot.cogs.media_tracker.cog.httpx.AsyncClient", make_client)
    return responses


def rss_feed(*items: str) -> str:
    """Build a feed with namespaces used by the adapters."""
    return (
        '<rss version="2.0" xmlns:letterboxd="https://letterboxd.com/" '
        'xmlns:tmdb="https://www.themoviedb.org/" xmlns:backloggd="https://backloggd.com/">'
        f"<channel><title>Media feed</title>{''.join(items)}</channel></rss>"
    )


def movie_item(title: str, slug: str, published: str) -> str:
    """Build a film diary item."""
    return f"""<item><title>{escape(title)}</title><pubDate>{published}</pubDate>
        <link>https://letterboxd.com/example/film/{slug}/</link>
        <letterboxd:filmTitle>{escape(title)}</letterboxd:filmTitle>
        <letterboxd:filmYear>2004</letterboxd:filmYear><tmdb:movieId>1</tmdb:movieId>
        <description><![CDATA[<img src="https://example.com/poster.jpg">]]></description>
        </item>"""


def game_item(title: str, slug: str, published: str) -> str:
    """Build a Backloggd review item."""
    return f"""<item><title>{escape(title)}</title><pubDate>{published}</pubDate>
        <link>https://backloggd.com/u/player/review/{slug}/</link>
        <backloggd:user_rating>8</backloggd:user_rating></item>"""


def mock_channel(channel_id: int) -> Mock:
    """Create a text channel where cached membership checks succeed."""
    channel = Mock(spec=disnake.TextChannel, id=channel_id)
    channel.guild = Mock()
    channel.send = AsyncMock()
    return channel


async def movie_titles(db: DatabaseSQL) -> list[str]:
    """List stored movies in insertion order."""
    async with db.engine.connect() as conn:
        return list(await conn.scalars(select(WatchedMovieSQL.title).order_by(WatchedMovieSQL.id)))


@pytest.mark.asyncio
async def test_stale_letterboxd_feed_does_not_repost_movies(test_db: DatabaseSQL, feeds: FeedResponses) -> None:
    """Handle missing cutoff items, rewatches, and separate films published in the same second."""
    await test_db.upsert_row(UserSQL(discord_id=1, username="Example", letterboxd_username="example"))
    channel = mock_channel(10)
    cog = MediaTrackers(Mock(db=test_db, reload=False, get_channel=Mock(return_value=channel)))
    path = "/example/rss/"
    older = movie_item("Older film", "older-film", "Mon, 09 Nov 2026 03:01:08 +0000")
    first_watch = movie_item("Soul Plane", "soul-plane", "Mon, 09 Nov 2026 03:02:08 +0000")
    rewatch = movie_item("Soul Plane", "soul-plane", "Wed, 25 Nov 2026 06:04:39 +0000")
    same_second = movie_item("Another film", "another-film", "Wed, 25 Nov 2026 06:04:39 +0000")

    feeds[path] = rss_feed(first_watch, older)
    await cog._run_tracker(cog.letterboxd, [channel.id])  # noqa: SLF001
    channel.send.assert_not_awaited()

    feeds[path] = rss_feed(rewatch, first_watch, older)
    await cog._run_tracker(cog.letterboxd, [channel.id])  # noqa: SLF001
    channel.send.assert_awaited_once()

    async with test_db.engine.begin() as conn:
        await conn.execute(update(WatchedMovieSQL).values(published_date_utc=None))

    channel.send.reset_mock()
    feeds[path] = rss_feed(older, first_watch)
    await cog._run_tracker(cog.letterboxd, [channel.id])  # noqa: SLF001
    channel.send.assert_not_awaited()

    feeds[path] = rss_feed(older, rewatch, same_second, same_second)
    await cog._run_tracker(cog.letterboxd, [channel.id])  # noqa: SLF001
    await cog._run_tracker(cog.letterboxd, [channel.id])  # noqa: SLF001
    channel.send.assert_awaited_once()
    assert await movie_titles(test_db) == ["Soul Plane", "Older film", "Soul Plane", "Another film"]


@pytest.mark.asyncio
async def test_letterboxd_compares_publication_times_across_offset_change(
    test_db: DatabaseSQL, feeds: FeedResponses
) -> None:
    """Use the original offset when the legacy item appears in the feed."""
    await test_db.upsert_row(UserSQL(discord_id=1, username="Example", letterboxd_username="example"))
    cog = MediaTrackers(Mock(db=test_db, reload=False))
    path = "/example/rss/"
    before = movie_item("Before", "before", "Sun, 5 Apr 2026 02:40:00 +1300")
    after = movie_item("After", "after", "Sun, 5 Apr 2026 02:10:00 +1200")
    stale = movie_item("Stale", "stale", "Sun, 5 Apr 2026 02:50:00 +1300")
    feeds[path] = rss_feed(before)
    await cog._run_tracker(cog.letterboxd, [])  # noqa: SLF001

    async with test_db.engine.begin() as conn:
        await conn.execute(update(WatchedMovieSQL).values(published_date_utc=None))

    feeds[path] = rss_feed(after, before)
    await cog._run_tracker(cog.letterboxd, [])  # noqa: SLF001
    assert await movie_titles(test_db) == ["Before", "After"]
    async with test_db.engine.connect() as conn:
        published = await conn.scalar(
            select(WatchedMovieSQL.published_date_utc).where(WatchedMovieSQL.title == "After")
        )
        assert published == datetime.datetime.fromisoformat("2026-04-04T14:10:00")

    feeds[path] = rss_feed(stale, before)
    await cog._run_tracker(cog.letterboxd, [])  # noqa: SLF001
    assert await movie_titles(test_db) == ["Before", "After"]

    async with test_db.engine.begin() as conn:
        await conn.execute(update(WatchedMovieSQL).values(published_date_utc=None))

    feeds[path] = rss_feed(stale, before, after)
    await cog._run_tracker(cog.letterboxd, [])  # noqa: SLF001
    assert await movie_titles(test_db) == ["Before", "After"]


@pytest.mark.asyncio
async def test_delivery_retries_only_the_failed_batch_and_preserves_feed_order(
    test_db: DatabaseSQL, feeds: FeedResponses
) -> None:
    """Deliver all 12 entries and keep only the failed channel's unsent batch through a reload."""
    await test_db.upsert_row(UserSQL(discord_id=1, username="Example", letterboxd_username="example"))
    first, second = mock_channel(10), mock_channel(20)
    bot = Mock(db=test_db, reload=False, get_channel=Mock(side_effect={10: first, 20: second}.get))
    cog = MediaTrackers(bot)
    path = "/example/rss/"
    initial = movie_item("Initial", "initial", "Mon, 09 Nov 2026 03:01:08 +0000")
    feeds[path] = rss_feed(initial)
    await cog._run_tracker(cog.letterboxd, [20, 10])  # noqa: SLF001
    first.send.assert_not_awaited()
    second.send.assert_not_awaited()

    failure = disnake.HTTPException(Mock(status=503, reason="Unavailable"), "Unavailable")
    second.send.side_effect = [None, failure]
    titles = [f"Film {index}" for index in range(12)]
    feeds[path] = rss_feed(
        *(movie_item(title, f"film-{index}", "Wed, 25 Nov 2026 06:04:39 +0000") for index, title in enumerate(titles)),
        initial,
    )
    await cog._run_tracker(cog.letterboxd, [20, 10])  # noqa: SLF001
    successful_batches = [call.kwargs["embeds"] for call in first.send.await_args_list]
    assert [len(batch) for batch in successful_batches] == [10, 2]
    assert [embed.fields[0].value for batch in successful_batches for embed in batch] == titles
    pending = await test_db.get_pending_media_notifications("letterboxd", [10, 20])
    assert [(message.channel_id, len(message.embeds)) for message in pending] == [(20, 2)]

    reloaded = MediaTrackers(bot)
    second.send.reset_mock(side_effect=True)
    first.send.reset_mock()
    feeds[path] = httpx.ReadTimeout("Feed unavailable")
    await reloaded._run_tracker(reloaded.letterboxd, [20, 10])  # noqa: SLF001
    first.send.assert_not_awaited()
    second.send.assert_awaited_once()
    assert [embed.fields[0].value for embed in second.send.await_args.kwargs["embeds"]] == titles[10:]
    assert not await test_db.get_pending_media_notifications("letterboxd", [10, 20])


@pytest.mark.asyncio
async def test_outbox_write_failure_does_not_advance_the_cutoff(test_db: DatabaseSQL, feeds: FeedResponses) -> None:
    """Roll back the media entries when writing their pending messages fails."""
    await test_db.upsert_row(UserSQL(discord_id=1, username="Example", letterboxd_username="example"))
    channel = mock_channel(10)
    cog = MediaTrackers(Mock(db=test_db, reload=False, get_channel=Mock(return_value=channel)))
    path = "/example/rss/"
    initial = movie_item("Initial", "initial", "Mon, 09 Nov 2026 03:01:08 +0000")
    feeds[path] = rss_feed(initial)
    await cog._run_tracker(cog.letterboxd, [10])  # noqa: SLF001

    async with test_db.engine.begin() as conn:
        await conn.execute(
            text("""
            CREATE TRIGGER fail_outbox BEFORE INSERT ON media_notifications
            BEGIN SELECT RAISE(ABORT, 'outbox unavailable'); END
        """)
        )
    feeds[path] = rss_feed(movie_item("New", "new", "Wed, 25 Nov 2026 06:04:39 +0000"), initial)
    await cog._run_tracker(cog.letterboxd, [10])  # noqa: SLF001
    assert await movie_titles(test_db) == ["Initial"]
    channel.send.assert_not_awaited()

    async with test_db.engine.begin() as conn:
        await conn.execute(text("DROP TRIGGER fail_outbox"))
    await cog._run_tracker(cog.letterboxd, [10])  # noqa: SLF001
    assert await movie_titles(test_db) == ["Initial", "New"]
    channel.send.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("failure", "warning"),
    [(TimeoutError(), "TimeoutError()"), (httpx.ReadTimeout("Feed unavailable"), "ReadTimeout('Feed unavailable')")],
)
async def test_backloggd_skips_bad_feed_and_malformed_item(
    test_db: DatabaseSQL,
    feeds: FeedResponses,
    caplog: pytest.LogCaptureFixture,
    failure: httpx.ReadTimeout | TimeoutError,
    warning: str,
) -> None:
    """Log feed failures and continue processing other accounts' games.

    Parameters
    ----------
    test_db : DatabaseSQL
        The temporary database for linked accounts and logged games.
    feeds : FeedResponses
        The fake responses keyed by feed URL path.
    caplog : pytest.LogCaptureFixture
        The captured logs to check for the fetch warning.
    failure : httpx.ReadTimeout or TimeoutError
        The exception to raise for an unavailable feed.
    warning : str
        The expected exception representation in the warning.

    """
    cog = MediaTrackers(Mock(db=test_db, reload=False))
    await cog._run_tracker(cog.backloggd, [])  # noqa: SLF001
    await cog._run_tracker(cog.letterboxd, [])  # noqa: SLF001
    await test_db.upsert_row(UserSQL(discord_id=1, username="Unavailable", backloggd_username="unavailable"))
    await test_db.upsert_row(UserSQL(discord_id=2, username="Player", backloggd_username="player"))
    feeds["/u/unavailable/reviews/rss/"] = failure
    feeds["/u/player/reviews/rss/"] = rss_feed(
        game_item("No release year", "invalid", "Wed, 25 Nov 2026 06:05:39 +0000"),
        game_item("Example Game (2020)", "valid", "Wed, 25 Nov 2026 06:04:39 +0000"),
    )

    await cog._run_tracker(cog.backloggd, [])  # noqa: SLF001
    assert f"Could not fetch backloggd feed for unavailable: {warning}" in caplog.text
    async with test_db.engine.connect() as conn:
        rows = (
            await conn.execute(select(LoggedGameSQL.title, LoggedGameSQL.game_year, LoggedGameSQL.user_rating))
        ).all()
    assert rows == [("Example Game", 2020, 4.0)]


def test_embed_batches_keep_repeated_urls_and_respect_character_limit() -> None:
    """Send repeated URLs separately and keep messages below the total text limit."""
    first = disnake.Embed(description="A" * 4000, url="https://example.com/one")
    too_large_together = disnake.Embed(description="B" * 2500, url="https://example.com/two")
    repeated_url = disnake.Embed(description="C", url="https://example.com/two")
    assert list(batch_embeds([first, too_large_together, repeated_url])) == [
        [first],
        [too_large_together],
        [repeated_url],
    ]
