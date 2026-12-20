import asyncio
from contextlib import ExitStack

import aiohttp
import disnake
import yaml
from disnake.ext import tasks
from pydantic import BaseModel, Field, field_validator
from watchdog.observers import Observer

from slashbot.bot.custom_bot import CustomInteractionBot
from slashbot.bot.custom_cog import CustomCog
from slashbot.clock import calculate_seconds_until
from slashbot.settings import get_settings
from slashbot.watchers import ScheduledPostWatcher


class ScheduledPost(BaseModel):
    """Pydantic model for scheduled posts."""

    title: str
    channels: list[int]
    files: list[str] | None = Field(default_factory=list)
    users: list[int] | None = Field(default_factory=list)
    day: int
    hour: int
    minute: int
    markov_seed_word: str | None = None
    message: str | None = None
    time_until_post: float = 0

    @field_validator("day")
    @classmethod
    def _validate_day(cls, value: int) -> int:
        if not (0 <= value <= 6):  # noqa: PLR2004
            msg = "day must be between 0 and 6"
            raise ValueError(msg)
        return value

    @field_validator("hour")
    @classmethod
    def _validate_hour(cls, value: int) -> int:
        if not (0 <= value <= 23):  # noqa: PLR2004
            msg = "hour must be between 0 and 23"
            raise ValueError(msg)
        return value

    @field_validator("minute")
    @classmethod
    def _validate_minute(cls, value: int) -> int:
        if not (0 <= value <= 59):  # noqa: PLR2004
            msg = "minute must be between 0 and 59"
            raise ValueError(msg)
        return value

    @field_validator("channels", mode="before")
    @classmethod
    def _validate_channels(cls, value: int | list[int]) -> int | list[int]:
        if isinstance(value, int):
            value = [value]
        elif isinstance(value, list):
            if not all(isinstance(item, int) for item in value):
                msg = "all items in channels must be integers"
                raise ValueError(msg)
        elif not isinstance(value, int):
            msg = "channels must be an integer or a list of integers"
            raise TypeError(msg)
        return value

    @field_validator("files", mode="before")
    @classmethod
    def _validate_files(cls, value: str | list[str] | None) -> str | list[str] | None:
        if value is None:
            return value
        if isinstance(value, str):
            return [value]
        if isinstance(value, list) and all(isinstance(item, str) for item in value):
            return value
        msg = "files must be a string or a list of strings"
        raise ValueError(msg)


class ScheduledPosts(CustomCog):
    """Scheduled post cog.

    Scheduled posts should be added to self.scheduled_posts using a Post
    class.
    """

    # Special methods ----------------------------------------------------------

    def __init__(self, bot: CustomInteractionBot) -> None:
        """Initialise the cog.

        Parameters
        ----------
        bot : SlashbotInterationBot
            The bot object.

        """
        super().__init__(bot)

        self.scheduled_posts: list[ScheduledPost] = []
        self.posts_path = get_settings().files.scheduled_posts.absolute()
        self.observer = None

    async def cog_load(self) -> None:
        """Start the post loop and its file watcher."""
        await super().cog_load()
        if self._unloaded:
            return
        observer = Observer()
        observer.schedule(
            ScheduledPostWatcher(self.posts_path, asyncio.get_running_loop(), self.reload_scheduled_posts),
            path=str(self.posts_path.parent),
        )
        observer.start()
        self.observer = observer

    def cog_unload(self) -> None:
        """Stop the post loop and its file watcher."""
        super().cog_unload()
        if self.observer is not None:
            self.observer.stop()
            self.observer.join()
            self.observer = None

    # Private methods ----------------------------------------------------------

    def calculate_time_until_post(self) -> None:
        """Calculate the length until a post is to be posted.

        This function doesn't return anything. It modifies self.scheduled_posts
        in place.
        """
        delays = {}
        for post in self.scheduled_posts:
            slot = (post.day, post.hour, post.minute)
            if slot not in delays:
                delays[slot] = calculate_seconds_until(*slot, 7)
            post.time_until_post = delays[slot]

    def order_scheduled_posts_by_soonest(self) -> None:
        """Order the scheduled posts by the soonest post."""
        self.calculate_time_until_post()
        self.scheduled_posts.sort(key=lambda x: x.time_until_post)

    def get_scheduled_posts(self) -> None:
        """Load valid posts from the YAML file."""
        self.log_debug("Loading scheduled posts from %s", self.posts_path)
        try:
            with self.posts_path.open(encoding="utf-8") as file_in:
                posts_data = yaml.safe_load(file_in)
        except Exception:
            self.log_exception("Failed to load scheduled posts from %s", self.posts_path)
            raise
        posts = []
        for post in posts_data or []:
            try:
                posts.append(ScheduledPost(**post))
            except (TypeError, ValueError) as e:
                self.log_warning(
                    "Post '%s' is not valid: %s",
                    post.get("title", "unknown") if isinstance(post, dict) else "unknown",
                    e,
                )
                continue
        self.scheduled_posts = posts
        self.log_info("%d scheduled posts loaded from %s", len(posts), self.posts_path)
        self.order_scheduled_posts_by_soonest()

    def reload_scheduled_posts(self) -> None:
        """Reload the posts on file modify."""
        if self.observer is None:
            return
        self.log_info("Scheduled-post file changed; reloading posts")
        try:
            self.get_scheduled_posts()
        except Exception:  # noqa: BLE001
            self.log_exception("Failed to reload scheduled posts")
            return
        task = self.post_loop.get_task()
        if task is None or task.done():
            self.post_loop.start()
            return

        def restart_after_cancel(_task: asyncio.Task[None]) -> None:
            if self.observer is not None and not self.post_loop.is_running():
                self.post_loop.start()

        task.add_done_callback(restart_after_cancel)
        self.post_loop.cancel()

    # Task ---------------------------------------------------------------------

    @tasks.loop(seconds=1)
    async def post_loop(self) -> None:
        """Wait for each weekly deadline and isolate failures by post and channel."""
        await self.bot.wait_until_ready()

        if not self.scheduled_posts:
            self.get_scheduled_posts()

        loop = asyncio.get_running_loop()
        started = loop.time()
        self.order_scheduled_posts_by_soonest()
        for post in self.scheduled_posts:
            delay = max(0, started + post.time_until_post - loop.time())
            self.log_info("Waiting %.1f seconds until posting %s", delay, post.title)
            await asyncio.sleep(delay)
            try:
                message = self._post_message(post)
            except (OSError, ValueError):
                self.log_exception("Cannot prepare scheduled post '%s'", post.title)
                continue
            for channel_id in post.channels:
                try:
                    channel = await self.bot.fetch_channel(channel_id)
                    if not isinstance(channel, disnake.TextChannel | disnake.DMChannel):
                        self.log_error("Scheduled post '%s' has invalid channel %s", post.title, channel_id)
                        continue
                    with ExitStack() as stack:
                        files = []
                        for path in post.files or []:
                            attachment = await asyncio.to_thread(disnake.File, path)
                            stack.callback(attachment.close)
                            files.append(attachment)
                        await channel.send(message, files=files or None)
                except (aiohttp.ClientError, disnake.HTTPException, OSError, ValueError):
                    self.log_exception("Cannot send scheduled post '%s' to %s", post.title, channel_id)
                    continue
                self.log_info("Sent scheduled post '%s' to channel %s", post.title, channel_id)

    def _post_message(self, post: ScheduledPost) -> str:
        """Build the shared message for a scheduled post.

        Parameters
        ----------
        post : ScheduledPost
            Post with optional mentions and Markov seed.

        Returns
        -------
        str
            Message to send to each channel.

        """
        parts = [f"<@{user}>" for user in post.users or []]
        if post.message:
            parts.append(post.message)
        if post.markov_seed_word:
            seed = post.markov_seed_word
            sentence = self.get_random_markov_sentence(seed, 1)
            if isinstance(sentence, str):
                parts.append(sentence.replace(seed, f"**{seed}**").strip())
        return " ".join(parts)

    @post_loop.error
    async def post_loop_error(self, exception: BaseException) -> None:
        """Log an unexpected scheduled-post worker failure."""
        self.log_error("Scheduled-post worker stopped unexpectedly: %s", exception)

    @post_loop.before_loop
    async def wait(self) -> None:
        """Wait for bot to be ready."""
        await self.bot.wait_until_ready()
