"""Regression tests for settings reload and its effects on the running bot."""

import asyncio
import re
from glob import escape
from pathlib import Path
from threading import Event
from unittest.mock import AsyncMock, Mock, call

import pytest
from disnake import ApplicationCommandInteraction
from disnake.ext.commands import InteractionBot
from watchdog.events import FileModifiedEvent, FileMovedEvent, FileOpenedEvent
from watchdog.observers.polling import PollingObserver

from slashbot import settings, watchers
from slashbot.bot.custom_bot import CustomInteractionBot
from slashbot.bot.custom_command import slash_command_with_cooldown
from slashbot.messages import send_message_to_channel
from slashbot.settings import Settings, apply_settings, get_settings
from slashbot.watchers import watch_settings

_EXAMPLE_CONFIG = Path(__file__).resolve().parents[2] / "bot-config.toml"


@pytest.fixture
def config_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Select an isolated configuration file for the test.

    Parameters
    ----------
    tmp_path : Path
        The temporary directory for the test configuration.
    monkeypatch : pytest.MonkeyPatch
        The fixture used to restore the configuration path and settings snapshot.

    Returns
    -------
    Path
        The selected temporary configuration file.

    """
    path = tmp_path / "bot[testing].toml"
    path.write_bytes(_EXAMPLE_CONFIG.read_bytes())
    monkeypatch.setenv("BOT_CONFIG", str(path))
    monkeypatch.setattr(settings, "_active_settings", None)
    return path


def _with_max_chars(toml: str, value: str) -> str:
    """Replace the Discord character limit in a test configuration.

    Parameters
    ----------
    toml : str
        The configuration text containing the ``max_chars`` setting.
    value : str
        The replacement text, which may be invalid to exercise reload failures.

    Returns
    -------
    str
        The configuration text with the replacement value.

    """
    return re.sub(r"^max_chars\s*=.*$", f"max_chars = {value}", toml, flags=re.MULTILINE)


@pytest.mark.asyncio
async def test_reload_updates_live_consumers_and_retains_startup_fields(config_path: Path) -> None:
    """Apply a mixed edit while keeping the original snapshot readable."""
    active = get_settings()
    assert active.config_file == str(config_path.resolve())
    assert active is get_settings()
    interaction = Mock()
    interaction.channel.send = AsyncMock()
    message = "four five"
    assert len(await send_message_to_channel(message, interaction, dont_tag_user=True)) == 1

    candidate = Settings.from_toml(config_path)
    max_chars = 5
    candidate.discord.max_chars = max_chars
    candidate.cogs.chatbot.enabled = not active.cogs.chatbot.enabled
    candidate.cogs.reminders.check_period = active.cogs.reminders.check_period + 1
    candidate.files.database = config_path.with_suffix(".db")
    candidate.keys.claude = "replacement-test-key"
    applied, restart_required = apply_settings(candidate)

    assert applied
    assert set(restart_required) == {"cogs.chatbot.enabled", "cogs.reminders.check_period", "files.database", "keys"}
    interaction.channel.send.reset_mock()
    await send_message_to_channel(message, interaction, dont_tag_user=True)
    assert interaction.channel.send.await_args_list == [call(" four "), call("five")]
    updated = get_settings()
    assert updated.discord.max_chars == max_chars
    assert active.discord.max_chars != updated.discord.max_chars
    assert updated.cogs.chatbot.enabled == active.cogs.chatbot.enabled
    assert updated.cogs.reminders == active.cogs.reminders
    assert updated.files.database == active.files.database
    assert updated.keys == active.keys
    assert apply_settings(candidate) == (False, restart_required)
    assert get_settings() is updated


def test_reload_changes_new_and_expired_cooldown_buckets(config_path: Path) -> None:
    """Preserve active cooldown buckets and explicit overrides across a reload."""
    active = get_settings()

    @slash_command_with_cooldown()
    async def command(_interaction: ApplicationCommandInteraction) -> None:
        pass

    @slash_command_with_cooldown(rate=7, per=15)
    async def command_with_overrides(_interaction: ApplicationCommandInteraction) -> None:
        pass

    user = Mock()
    user.author.id = 1
    new_user = Mock()
    new_user.author.id = 2
    buckets = command._buckets  # noqa: SLF001
    original = buckets.get_bucket(user, current=1000)
    assert original is not None
    original.update_rate_limit(current=1000)

    candidate = Settings.from_toml(config_path)
    candidate.cooldown.rate = active.cooldown.rate + 1
    candidate.cooldown.standard = active.cooldown.standard + 2
    assert apply_settings(candidate) == (True, [])
    assert buckets.get_bucket(user, current=1001) is original

    new_bucket = buckets.get_bucket(new_user, current=1001)
    expired_bucket = buckets.get_bucket(user, current=1001 + original.per)
    for bucket in (new_bucket, expired_bucket):
        assert bucket is not None
        assert (bucket.rate, bucket.per) == (candidate.cooldown.rate, candidate.cooldown.standard)
    override = command_with_overrides._buckets.get_bucket(new_user, current=1001)  # noqa: SLF001
    assert override is not None
    assert (override.rate, override.per) == (7, 15)


@pytest.mark.asyncio
async def test_watch_settings_handles_saves_and_recovers(config_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Reload actual file changes and retain working settings through failed reads."""
    # Exercise real filesystem changes in environments where native events are sandboxed.
    monkeypatch.setattr(watchers, "Observer", lambda: PollingObserver(timeout=0.02))
    logs: asyncio.Queue[str] = asyncio.Queue()
    logger = Mock()
    logger.log_info.side_effect = logger.log_warning.side_effect = lambda message, *args: logs.put_nowait(
        message % args
    )
    monkeypatch.setattr(watchers, "Logger", lambda: logger)
    initial = get_settings()
    value = initial.discord.max_chars
    toml = config_path.read_text(encoding="utf-8")
    config_path.write_text(_with_max_chars(toml, str(value - 1)), encoding="utf-8")
    task = asyncio.create_task(watch_settings(config_path))
    try:
        # The initial reconciliation picks up a save from before the observer started.
        assert "Reloaded bot configuration" in await asyncio.wait_for(logs.get(), timeout=5)
        assert get_settings().discord.max_chars == value - 1

        for invalid, reason in (("[", "invalid TOML"), ('"private-value"', "invalid settings")):
            config_path.write_text(_with_max_chars(toml, invalid), encoding="utf-8")
            warning = await asyncio.wait_for(logs.get(), timeout=5)
            assert reason in warning
            assert get_settings().discord.max_chars == value - 1
            assert "private-value" not in warning

        config_path.unlink()
        assert "file could not be read" in await asyncio.wait_for(logs.get(), timeout=5)
        assert get_settings().discord.max_chars == value - 1

        # Two quick direct writes converge on the latest edit.
        config_path.write_text(_with_max_chars(toml, str(value - 2)), encoding="utf-8")
        config_path.write_text(_with_max_chars(toml, str(value - 3)), encoding="utf-8")
        assert "Reloaded bot configuration" in await asyncio.wait_for(logs.get(), timeout=5)
        assert get_settings().discord.max_chars == value - 3

        temp = config_path.with_suffix(".tmp")
        temp.write_text(_with_max_chars(toml, str(value - 4)), encoding="utf-8")
        temp.replace(config_path)
        assert "Reloaded bot configuration" in await asyncio.wait_for(logs.get(), timeout=5)
        assert get_settings().discord.max_chars == value - 4
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task


@pytest.mark.asyncio
async def test_file_watcher_filters_unrelated_events(config_path: Path) -> None:
    """Ignore other paths and read events, and match a move's destination."""
    on_change = Mock()
    path = str(config_path)
    temp = str(config_path.with_suffix(".tmp"))
    handler = watchers.FileChangeWatcher(asyncio.get_running_loop(), on_change, pattern=escape(path))
    handler.dispatch(FileModifiedEvent(temp))
    handler.dispatch(FileOpenedEvent(path))
    await asyncio.sleep(0)
    on_change.assert_not_called()
    handler.dispatch(FileMovedEvent(temp, path))
    await asyncio.sleep(0)
    on_change.assert_called_once_with()


@pytest.mark.asyncio
async def test_shutdown_during_settings_read_prevents_publication(
    config_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Stop the observer and discard a candidate still being read at shutdown."""
    initial = get_settings()
    candidate = Settings.from_toml(config_path)
    candidate.discord.max_chars -= 1
    entered = asyncio.Event()
    release = Event()
    finished = asyncio.Event()
    loop = asyncio.get_running_loop()
    observer = Mock()
    monkeypatch.setattr(watchers, "Observer", lambda: observer)

    def read_candidate(_path: Path) -> Settings:
        loop.call_soon_threadsafe(entered.set)
        release.wait(timeout=5)
        loop.call_soon_threadsafe(finished.set)
        return candidate

    monkeypatch.setattr(Settings, "from_toml", read_candidate)
    task = asyncio.create_task(watch_settings(config_path))
    try:
        await asyncio.wait_for(entered.wait(), timeout=5)
    finally:
        task.cancel()
        try:
            with pytest.raises(asyncio.CancelledError):
                await task
        finally:
            release.set()
    await asyncio.wait_for(finished.wait(), timeout=5)
    observer.stop.assert_called_once_with()
    observer.join.assert_called_once_with()
    assert get_settings() is initial


@pytest.mark.asyncio
async def test_bot_start_owns_watcher_lifecycle(config_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Cancel and await the watcher when the connection closes."""
    started = asyncio.Event()
    stopped = asyncio.Event()

    async def watch(path: Path) -> None:
        assert path == config_path
        started.set()
        try:
            await asyncio.Future()
        finally:
            stopped.set()

    login_value = "test-token"

    async def start_discord(_bot: InteractionBot, token: str, **options: bool) -> None:
        assert token == login_value
        assert options == {"reconnect": False, "ignore_session_start_limit": True}
        await asyncio.wait_for(started.wait(), timeout=5)

    monkeypatch.setattr("slashbot.bot.custom_bot.watch_settings", watch)
    monkeypatch.setattr(InteractionBot, "start", start_discord)
    get_settings().files.database = config_path.with_suffix(".db")
    bot = CustomInteractionBot(settings_path=config_path)
    try:
        await bot.start(login_value, reconnect=False, ignore_session_start_limit=True)
        assert stopped.is_set()
    finally:
        await bot.close()
