"""Regression tests for settings reload and its effects on the running bot."""

import asyncio
import re
import sys
from collections.abc import Callable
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
from slashbot.bot.custom_cog import CustomCog
from slashbot.bot.custom_command import slash_command_with_cooldown
from slashbot.cli import run
from slashbot.cogs.markov.cog import Markov
from slashbot.markov import MarkovGeneratorType, MarkovTextGenerator, save_chain, train_chain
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


@pytest.mark.parametrize(
    ("configured", "flags", "expected"),
    [
        (None, (), (True, True)),
        ((False, True), (), (False, False)),
        ((True, True), (), (True, True)),
        ((True, False), (), (True, False)),
        ((False, True), ("--on-the-fly-markov",), (True, False)),
        ((False, True), ("--on-the-fly-markov", "--enable-markov-cache"), (True, True)),
    ],
)
def test_markov_startup_mode(
    monkeypatch: pytest.MonkeyPatch,
    config_path: Path,
    configured: tuple[bool, bool] | None,
    flags: tuple[str, ...],
    expected: tuple[bool, bool],
) -> None:
    """Check the Markov model and cache selected during CLI startup.

    Parameters
    ----------
    monkeypatch : pytest.MonkeyPatch
        The fixture used to isolate CLI arguments and bot startup.
    config_path : Path
        The isolated TOML file read at startup.
    configured : tuple[bool, bool] | None
        The explicit mode and cache settings, or None to exercise the default mode.
    flags : tuple[str, ...]
        The launch flags passed to Slashbot.
    expected : tuple[bool, bool]
        The expected on-the-fly mode and cache behaviour at startup.

    """
    if configured is None:
        config_path.write_text(config_path.read_text().replace("on_the_fly = true\n", ""))
    settings = get_settings().markov
    if configured is not None:
        settings.on_the_fly, settings.enable_pregen_sentences = configured
    monkeypatch.setattr(sys, "argv", ["slashbot", *flags])
    generator = Mock()
    monkeypatch.setattr(run, "MarkovTextGenerator", generator)
    startup_boundary = RuntimeError
    bot = Mock(side_effect=startup_boundary)
    monkeypatch.setattr(run, "CustomInteractionBot", bot)

    cli = run.Slashbot()
    with pytest.raises(startup_boundary):
        cli.initialise_bot(cli.parse_args())

    expected_mode, expected_cache = expected
    expected_path = settings.current_chain_location if expected_mode else Path("data/markov/markov-sentences.json")
    generator.assert_called_once_with(
        expected_path, compile_chain=settings.compile_chain, retain_uncompiled_chain=False, allow_missing=True
    )
    assert bot.call_args.kwargs["enable_markov_cache"] is expected_cache
    assert (bot.call_args.kwargs["load_markov"] is None) == ("--on-the-fly-markov" in flags)


@pytest.mark.parametrize(
    ("mode", "missing_file"),
    [
        ("pregenerated", "markov-sentences.json"),
        ("configured", "chain-2.pickle"),
        ("forced", "chain-2.pickle"),
    ],
)
def test_startup_without_markov_data(
    monkeypatch: pytest.MonkeyPatch,
    config_path: Path,
    caplog: pytest.LogCaptureFixture,
    mode: str,
    missing_file: str,
) -> None:
    """Start Discord with a generator that reports missing Markov data.

    Parameters
    ----------
    monkeypatch : pytest.MonkeyPatch
        The fixture used to isolate CLI startup from Discord and local data.
    config_path : Path
        The isolated TOML file in a directory without Markov data.
    caplog : pytest.LogCaptureFixture
        The fixture used to capture the startup warning.
    mode : str
        Whether to use the bank, configure on-the-fly generation in TOML, or force it through launch flags.
    missing_file : str
        The expected filename in the startup warning.

    """
    monkeypatch.chdir(config_path.parent)
    flags = ("--on-the-fly-markov", "--enable-markov-cache") if mode == "forced" else ()
    monkeypatch.setattr(sys, "argv", ["slashbot", "--debug", *flags])
    settings = get_settings()
    settings.markov.on_the_fly = mode == "configured"
    bot = Mock(cogs={}, initialise_database=AsyncMock())
    make_bot = Mock(return_value=bot)
    monkeypatch.setattr(run, "CustomInteractionBot", make_bot)
    monkeypatch.setattr(run, "setup_logging", Mock())

    with asyncio.Runner() as runner:
        monkeypatch.setattr(run.asyncio, "get_event_loop", runner.get_loop)
        assert run.entry_point() == 0

    generator = make_bot.call_args.kwargs["markov_generator"]
    assert generator.type == MarkovGeneratorType.UNKNOWN
    error_message = "Markov generation is unavailable because the Markov data file is missing."
    assert generator.generate_response() == [error_message]
    assert generator.generate_response(2, "cat") == [error_message, error_message]
    bot.run.assert_called_once_with(settings.keys.development_token)
    assert any("Markov data file is missing" in message and missing_file in message for message in caplog.messages)
    load_replacement = make_bot.call_args.kwargs["load_markov"]
    if load_replacement is not None:
        selected = MarkovGeneratorType.ON_THE_FLY if mode == "configured" else MarkovGeneratorType.PREGEN
        with pytest.raises(FileNotFoundError):
            load_replacement(selected)


@pytest.mark.asyncio
async def test_reload_switches_markov_model_and_keeps_it_on_failure(config_path: Path) -> None:
    """Switch both ways and keep serving replies when a chain fails to load.

    Parameters
    ----------
    config_path : Path
        The isolated TOML configuration used by the settings watcher.

    """
    chain_config = config_path.read_text()
    bank_config = chain_config.replace("on_the_fly = true", "on_the_fly = false")
    config_path.write_text(bank_config)
    chain_path = config_path.with_suffix(".pickle")
    bank_path = config_path.with_suffix(".json")
    bank_path.write_text('{"?random": ["bank reply"]}')

    def load_markov(mode: MarkovGeneratorType) -> tuple[MarkovTextGenerator, bool]:
        """Load the requested test model.

        Parameters
        ----------
        mode : MarkovGeneratorType
            The generation mode to load.

        Returns
        -------
        tuple[MarkovTextGenerator, bool]
            The test model and whether to cache its replies.

        """
        on_the_fly = mode == MarkovGeneratorType.ON_THE_FLY
        return MarkovTextGenerator(chain_path if on_the_fly else bank_path), on_the_fly

    get_settings().files.database = config_path.with_suffix(".db")
    bot = CustomInteractionBot(markov_generator=MarkovTextGenerator(bank_path), load_markov=load_markov)
    cog = Markov(bot)
    cached_cog = CustomCog(bot)
    cached_cog.markov_seed_words = ["chain"]
    # Register the cache consumer without starting its Discord lifecycle.
    bot._CommonBotBase__cogs["cache test"] = cached_cog  # noqa: SLF001
    logger = Mock()
    reload_settings = watchers._reload_settings  # noqa: SLF001
    prepare_switch = bot._prepare_markov_switch  # noqa: SLF001
    try:
        config_path.write_text(chain_config)
        await reload_settings(config_path, logger, asyncio.Event(), prepare_markov_switch=prepare_switch)
        logger.log_exception.assert_called_once()
        assert not get_settings().markov.on_the_fly
        assert cog.generate_sentences() == ["bank reply"]

        chain = train_chain(["chain reply from the test", "chain reply from the corpus"])
        assert chain is not None
        save_chain(chain, chain_path)

        newer_save = asyncio.Event()

        async def supersede_switch(mode: MarkovGeneratorType) -> Callable[[], None]:
            """Signal a newer save immediately after a model is prepared.

            Parameters
            ----------
            mode : MarkovGeneratorType
                The generation mode to prepare.

            Returns
            -------
            Callable[[], None]
                The callback for activating the superseded model.

            """
            activate = await prepare_switch(mode)
            newer_save.set()
            return activate

        await reload_settings(config_path, logger, newer_save, prepare_markov_switch=supersede_switch)
        assert cog.generate_sentences() == ["bank reply"]

        await reload_settings(config_path, logger, asyncio.Event(), prepare_markov_switch=prepare_switch)
        assert get_settings().markov.on_the_fly
        assert bot.use_markov_cache
        assert cog.generate_sentences()[0].startswith("chain reply")
        await cached_cog._populate_markov_cache()  # noqa: SLF001
        assert cached_cog._markov_sentences["chain"]  # noqa: SLF001

        config_path.write_text(bank_config)
        await reload_settings(config_path, logger, asyncio.Event(), prepare_markov_switch=prepare_switch)
        assert not get_settings().markov.on_the_fly
        assert not bot.use_markov_cache
        assert cog.generate_sentences() == ["bank reply"]
        assert not cached_cog._markov_sentences  # noqa: SLF001
    finally:
        await bot.close()


@pytest.mark.asyncio
async def test_reload_updates_live_consumers_and_retains_startup_fields(config_path: Path) -> None:
    """Apply a mixed edit while keeping the original snapshot readable."""
    config = config_path.read_text(encoding="utf-8")
    config_without_models = re.sub(r"^(?:summary_model|slop_generator_model)\s*=.*\n", "", config, flags=re.MULTILINE)
    config_path.write_text(config_without_models, encoding="utf-8")
    active = get_settings()
    assert active.config_file == str(config_path.resolve())
    assert active is get_settings()
    interaction = Mock()
    interaction.channel.send = AsyncMock()
    message = "four five"
    assert len(await send_message_to_channel(message, interaction, dont_tag_user=True)) == 1

    assert active.cogs.chatbot.summary_model == active.cogs.chatbot.slop_generator_model == "claude-haiku-5-5"
    config_path.write_text(
        config_without_models.replace(
            "[cogs.chatbot]\n",
            '[cogs.chatbot]\nsummary_model = "gemini-3.5-flash-lite"\nslop_generator_model = "claude-sonnet-5-6"\n',
        ),
        encoding="utf-8",
    )
    candidate = Settings.from_toml(config_path)
    max_chars = 5
    candidate.discord.max_chars = max_chars
    candidate.cogs.chatbot.enabled = not active.cogs.chatbot.enabled
    candidate.cogs.reminders.check_period = active.cogs.reminders.check_period + 1
    candidate.files.database = config_path.with_suffix(".db")
    candidate.keys.claude = "replacement-test-key"
    candidate.markov.on_the_fly = not active.markov.on_the_fly
    candidate.markov.enable_pregen_sentences = not active.markov.enable_pregen_sentences
    candidate.markov.compile_chain = not active.markov.compile_chain
    applied, restart_required = apply_settings(candidate)

    assert applied
    assert set(restart_required) == {
        "cogs.chatbot.enabled",
        "cogs.reminders.check_period",
        "files.database",
        "keys",
        "markov.compile_chain",
        "markov.enable_pregen_sentences",
        "markov.on_the_fly",
    }
    interaction.channel.send.reset_mock()
    await send_message_to_channel(message, interaction, dont_tag_user=True)
    assert interaction.channel.send.await_args_list == [call(" four "), call("five")]
    updated = get_settings()
    assert updated.discord.max_chars == max_chars
    assert active.discord.max_chars != updated.discord.max_chars
    assert updated.cogs.chatbot.enabled == active.cogs.chatbot.enabled
    assert updated.cogs.chatbot.summary_model == "gemini-3.5-flash-lite"
    assert updated.cogs.chatbot.slop_generator_model == "claude-sonnet-5-6"
    assert updated.cogs.reminders == active.cogs.reminders
    assert updated.files.database == active.files.database
    assert updated.keys == active.keys
    assert updated.markov.on_the_fly == active.markov.on_the_fly
    assert updated.markov.enable_pregen_sentences == active.markov.enable_pregen_sentences
    assert updated.markov.compile_chain == active.markov.compile_chain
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

    async def watch(path: Path, *, prepare_markov_switch: object = None) -> None:
        assert path == config_path
        assert prepare_markov_switch is None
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
