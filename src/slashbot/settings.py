"""Load, validate and publish Slashbot settings."""

import os
import tomllib
from pathlib import Path
from threading import RLock
from typing import Any, TypeVar

from pydantic import BaseModel, Field


class BaseCogSettings(BaseModel):
    """Base class for settings for a cog.

    Attributes
    ----------
    enabled : bool
        Whether the cog is enabled.

    """

    enabled: bool


class AdminCogSettings(BaseCogSettings):
    """Settings for the admin cog.

    Attributes
    ----------
    enabled : bool
        Whether the admin cog is enabled.

    """

    jerma_chance: float


class ChatBotCogSettings(BaseCogSettings):
    """Settings for chatbot cog.

    Attributes
    ----------
    enabled : bool
        Whether the chatbot cog is enabled.
    chat_token_window_size : int
        Number of tokens to keep in context window for chatting.
    channel_token_window_size : int
        Number of tokens to keep in context window for channel summarisation.
    max_images_in_window : int
        Maximum number of images allowed in context window.
    max_output_tokens : int
        Maximum number of tokens in model output.
    model_temperature : float
        Sampling temperature for model generation.
    default_model : str
        Name of the default chat model to use.
    default_chat_prompt : str
        Default prompt for chat.
    summary_model : str
        Supported LLM used to summarise channel conversations.
    slop_generator_model : str
        Supported LLM used by the slop generator.
    response_rate_limit : int
        Maximum responses to a user allowed per interval.
    rate_limit_interval : int
        Time interval for rate limiting (seconds).
    prefer_image_urls : bool
        Prefer HTTPS image URLs when the image MIME type is known.
    enable_web_search : bool
        Enable web search for Gemini chat replies.
    random_response_chance : float
        Probability of responding to an eligible server message, from 0 to 1.
    random_response_model : str
        Supported LLM used to generate random responses.

    """

    chat_token_window_size: int
    channel_token_window_size: int
    max_images_in_window: int
    max_output_tokens: int
    model_temperature: float
    default_model: str
    default_chat_prompt: str
    summary_model: str = "claude-haiku-5-5"
    slop_generator_model: str = "claude-haiku-5-5"
    response_rate_limit: int
    rate_limit_interval: int
    prefer_image_urls: bool
    enable_web_search: bool
    random_response_chance: float = Field(default=0.0, ge=0.0, le=1.0)
    random_response_model: str = "claude-haiku-5-5"


class MarkovCogSettings(BaseCogSettings):
    """Settings for the markov cog.

    Attributes
    ----------
    enabled : bool
        Whether the markov cog is enabled.
    random_response_chance : float
        The probability, between 0 and 1, of responding to any message with a
        random Markov sentence.
    update_hour : int
        The hour of the day (local time) at which to update the chain.
    update_minute : int
        The minute of the hour at which to update the chain.

    """

    random_response_chance: float = Field(default=0.002, ge=0.0, le=1.0)
    update_hour: int = Field(default=4, ge=0, le=23)
    update_minute: int = Field(default=0, ge=0, le=59)


class MessageArchiveCogSettings(BaseCogSettings):
    """Settings for the message archive cog.

    Attributes
    ----------
    enabled : bool
        Whether the message archive cog is enabled.
    database_location : Path
        Path to the SQLite database which messages are archived to.
    backfill_limit : int
        The maximum number of messages to look back through, per channel, when
        catching up on missed messages at launch. Each channel's entire
        available history is read once to populate grouped messages. A value
        of 0 disables the backfill entirely.

    """

    database_location: Path = Path("data/markov/messages.db")
    backfill_limit: int = Field(default=10000, ge=0)


class MediaTrackerCogSettings(BaseCogSettings):
    """Settings for the movie tracker cog.

    Attributes
    ----------
    enabled : bool
        Whether the movie tracker cog is enabled.
    update_interval : float
        Interval (minutes) between updates.
    letterboxd_channels : list[int]
        List of channel IDs to post updates to for letterboxd.
    backloggd_channels : list [int]
        List of channel IDs to post update to for backloggd.

    """

    update_interval: float
    letterboxd_channels: list[int]
    backloggd_channels: list[int]


class RemindersCogSettings(BaseCogSettings):
    """Settings for the reminders cog.

    Attributes
    ----------
    enabled : bool
        Whether the reminders cog is enabled.
    check_period : float
        The period, in seconds, of how often to check for due reminders

    """

    check_period: float


class ScheduledPostsCogSettings(BaseCogSettings):
    """Settings for the scheduled posts cog.

    Attributes
    ----------
    enabled : bool
        Whether the scheduled posts cog is enabled.

    """


class SpamCogSettings(BaseCogSettings):
    """Settings for the spam cog.

    Attributes
    ----------
    enabled : bool
        Whether the spam cog is enabled.

    """


class SpellcheckCogSettings(BaseCogSettings):
    """Settings for the spellcheck cog.

    Attributes
    ----------
    enabled : bool
        Whether the spellcheck cog is enabled.
    servers : dict[str, Any]
        Dictionary of spellcheck servers and users in that server enabled for.
    custom_dictionary : str
        Path to custom dictionary file.

    """

    servers: dict[str, Any]
    custom_dictionary: str


class ToolsCogSettings(BaseCogSettings):
    """Settings for the tools cog.

    Attributes
    ----------
    enabled : bool
        Whether the tools cog is enabled.

    """


class UsersCogSettings(BaseCogSettings):
    """Settings for the users cog.

    Attributes
    ----------
    enabled : bool
        Whether the users cog is enabled.

    """


class VideosCogSettings(BaseCogSettings):
    """Settings for the videos cog.

    Attributes
    ----------
    enabled : bool
        Whether the videos cog is enabled.

    """


class WeatherCogSettings(BaseCogSettings):
    """Settings for the weather cog.

    Attributes
    ----------
    enabled : bool
        Whether the weather cog is enabled.

    """


class CogSettings(BaseModel):
    """Cog settings.

    Attributes
    ----------
    admin : AdminCogSettings
        Settings for the admin cog.
    backlogged: BackloggdCogSettings
        Settings for the backloggd cog.
    chatbot : ChatBotCogSettings
        Settings for the chatbot cog.
    letterboxd: LetterboxdCogSettings
        Settings for the movie tracker cog.
    markov : MarkovCogSettings
        Settings for the markov cog.
    message_archive : MessageArchiveCogSettings
        Settings for the message archive cog.
    reminders : RemindersCogSettings
        Settings for the reminders cog.
    scheduled_posts : ScheduledPostsCogSettings
        Settings for the scheduled posts cog.
    spam : SpamCogSettings
        Settings for the spam cog.
    spelling : SpellcheckCogSettings
        Settings for the spellcheck cog.
    tools : ToolsCogSettings
        Settings for the tools cog.
    users : UsersCogSettings
        Settings for the users cog.
    videos : VideosCogSettings
        Settings for the videos cog.
    weather : WeatherCogSettings
        Settings for the weather cog.

    """

    admin: AdminCogSettings
    chatbot: ChatBotCogSettings
    markov: MarkovCogSettings
    message_archive: MessageArchiveCogSettings
    media_tracker: MediaTrackerCogSettings
    reminders: RemindersCogSettings
    scheduled_posts: ScheduledPostsCogSettings
    spam: SpamCogSettings
    spelling: SpellcheckCogSettings
    tools: ToolsCogSettings
    users: UsersCogSettings
    videos: VideosCogSettings
    weather: WeatherCogSettings


class CooldownSettings(BaseModel):
    """Command cooldown settings.

    Attributes
    ----------
    rate : int
        Number of allowed commands per interval.
    standard : int
        Standard cooldown time (seconds).
    no_cooldown_users : list[int]
        List of user IDs exempt from cooldown.
    no_cooldown_servers : list[int]
        List of server IDs exempt from cooldown.

    """

    rate: int
    standard: int
    no_cooldown_users: list[int]
    no_cooldown_servers: list[int]


class DiscordUserIds(BaseModel):
    """User IDs.

    Attributes
    ----------
    saultyevil : int
        Discord user ID for saultyevil.
    adam : int
        Discord user ID for adam.
    seventytwo : int
        Discord user ID for seventytwo.

    """

    saultyevil: int = 151378138612367360
    adam: int = 261097001301704704
    seventytwo: int = 176722208243187712
    zoomas: int = 88397356873039872


class DiscordChannelIds(BaseModel):
    """Channel IDs.

    Attributes
    ----------
    idiots : int
        Discord channel ID for idiots channel.

    """

    idiots: int = 237647756049514498


class DiscordServerIds(BaseModel):
    """Server IDs.

    Attributes
    ----------
    adult_children : int
        Discord server ID for adult_children server.

    """

    adult_children: int = 237647756049514498


class DiscordSettings(BaseModel):
    """Discord specific settings.

    Attributes
    ----------
    max_chars : int
        Maximum number of characters allowed in a message.
    development_servers : list[int]
        List of server IDs for development.
    users : DiscordUserIds
        User IDs for Discord users.
    channels : DiscordChannelIds
        Channel IDs for Discord channels.
    servers : DiscordServerIds
        Server IDs for Discord servers.

    """

    max_chars: int
    development_servers: list[int]
    users: DiscordUserIds = Field(default_factory=DiscordUserIds)
    channels: DiscordChannelIds = Field(default_factory=DiscordChannelIds)
    servers: DiscordServerIds = Field(default_factory=DiscordServerIds)


class Files(BaseModel):
    """File locations and settings.

    Attributes
    ----------
    database : Path
        Path to the database file.
    bad_words : Path
        Path to the bad words file.
    god_words : Path
        Path to the god words file.
    scheduled_posts : Path
        Path to the scheduled posts file.

    """

    database: Path
    bad_words: Path
    god_words: Path
    scheduled_posts: Path


class LoggingSettings(BaseModel):
    """Logfile settings.

    Attributes
    ----------
    log_location : str
        Path to the main log file.
    debug_log_location : str
        Path to the debug log file.
    logger_name : str
        Name of the logger.
    enale_profiling : bool
        Whether to enable profiling or not.

    """

    log_location: str = "logs/slashbot.log"
    debug_log_location: str = "logs/slashbot_debug.log"
    logger_name: str = "slashbot"
    enable_profiling: bool


class MarkovSettings(BaseModel):
    """Settings related to Markov generation.

    Attributes
    ----------
    enable_markov_training : bool
        Whether Markov training is enabled.
    enable_pregen_sentences : bool
        Whether pregeneration of sentences is enabled.
    num_pregen_sentences : int
        Number of pregenerated sentences to generate.
    pregenerate_limit : int
        Minimum number of sentences allowed before pre-generating more.
    current_chain_location : Path
        Path to the current Markov chain file.
    on_the_fly : bool
        Whether to generate replies from the chain at startup. Defaults to True.
    compile_chain : bool
        Whether to compile on-the-fly chains for generation. Defaults to False.

    """

    enable_markov_training: bool
    enable_pregen_sentences: bool
    num_pregen_sentences: int
    pregenerate_limit: int
    current_chain_location: Path = Path("data/markov/chain-2.pickle")
    on_the_fly: bool = True
    compile_chain: bool = False


class KeyStore(BaseModel):
    """Storage for API keys and the like.

    Attributes
    ----------
    run_token : str | None
        Token for running the bot.
    development_token : str | None
        Token for development environment.
    openai : str | None
        OpenAI API key.
    openweathermap : str | None
        OpenWeatherMap API key.
    google : str | None
        Google API key.
    wolframalpha : str | None
        WolframAlpha API key.
    gemini : str | None
        Gemini API key.

    """

    run_token: str | None = Field(default_factory=lambda: os.getenv("BOT_RUN_TOKEN"))
    development_token: str | None = Field(default_factory=lambda: os.getenv("BOT_DEVELOPMENT_TOKEN"))
    openai: str | None = Field(default_factory=lambda: os.getenv("BOT_OPENAI_API_KEY"))
    openweathermap: str | None = Field(default_factory=lambda: os.getenv("BOT_OWM_API_KEY"))
    google: str | None = Field(default_factory=lambda: os.getenv("BOT_GOOGLE_API_KEY"))
    wolframalpha: str | None = Field(default_factory=lambda: os.getenv("BOT_WOLFRAM_API_KEY"))
    gemini: str | None = Field(default_factory=lambda: os.getenv("BOT_GEMINI_API_KEY"))
    claude: str | None = Field(default_factory=lambda: os.getenv("BOT_ANTHROPIC_API_KEY"))


class Settings(BaseModel):
    """Settings for the bot.

    Attributes
    ----------
    config_file : str
        The path to the config file.
    cogs : CogSettings
        Settings for each cog.
    cooldown : CooldownSettings
        Settings for controlling global command cooldown.
    discord : DiscordSettings
        Settings specific for the bot's interaction with Discord.
    files : Files
        Locations of important files.
    logging : LoggingSettings
        Settings which configure the logging.
    markov : MarkovSettings
        Settings for Markov chain generation.
    key : KeyStore
        API keys.

    """

    config_file: str
    cogs: CogSettings
    cooldown: CooldownSettings
    discord: DiscordSettings
    files: Files
    logging: LoggingSettings
    markov: MarkovSettings
    keys: KeyStore = Field(default_factory=KeyStore)

    @classmethod
    def from_toml(cls, config_path: str | Path) -> "Settings":
        """Load the settings from a TOML file.

        Parameters
        ----------
        config_path : str | Path
            The path to the config file to load.

        Returns
        -------
        Settings
            A populated instance of the Settings class.

        """
        config_path = Path(config_path)
        with config_path.open("rb") as f:
            data = tomllib.load(f)

        data["config_file"] = str(config_path.resolve())
        return cls.model_validate(data)


def load_settings() -> Settings:
    """Read bot settings from the selected TOML file.

    Returns
    -------
    Settings
        Settings loaded from ``BOT_CONFIG`` or the default ``bot-config.toml``.

    """
    config_path = Path(os.getenv("BOT_CONFIG", "./bot-config.toml"))
    return Settings.from_toml(config_path)


_active_settings: Settings | None = None
_settings_lock = RLock()
_Model = TypeVar("_Model", bound=BaseModel)
_COG_STARTUP_FIELDS = {
    "chatbot": ("default_model", "default_chat_prompt"),
    "markov": ("update_hour", "update_minute"),
    "media_tracker": ("update_interval",),
    "message_archive": ("database_location",),
    "reminders": ("check_period",),
    "spelling": ("servers", "custom_dictionary"),
}


def get_settings() -> Settings:
    """Return the active settings snapshot, loading it on first use.

    Returns
    -------
    Settings
        The settings in effect at the time of the call. An operation can retain
        this snapshot to read consistent values across a reload.

    """
    global _active_settings  # noqa: PLW0603
    with _settings_lock:
        if _active_settings is None:
            _active_settings = load_settings()
        return _active_settings


def apply_settings(candidate: Settings, *, allow_markov_switch: bool = False) -> tuple[bool, list[str]]:
    """Publish runtime changes while retaining settings that require a restart.

    Parameters
    ----------
    candidate : Settings
        A validated snapshot of the settings read from disk.
    allow_markov_switch : bool
        Publish a new Markov mode when the bot has prepared its replacement model.

    Returns
    -------
    changed : bool
        Whether the active snapshot was replaced.
    restart_required : list[str]
        Dotted names of changed settings that still require a restart.

    """
    global _active_settings  # noqa: PLW0603
    restart_required: list[str] = []

    def keep_startup_values(active: _Model, new: _Model, section: str, *fields: str) -> _Model:
        """Retain startup values and record changed fields that require a restart.

        Parameters
        ----------
        active : _Model
            The active settings model that holds the startup values.
        new : _Model
            The corresponding model from the newly loaded settings.
        section : str
            The dotted prefix for reported field names. An empty string denotes the root.
        *fields : str
            The names of fields whose values can change only on restart.

        Returns
        -------
        _Model
            The candidate model with startup values retained for the specified fields.

        """
        prefix = f"{section}." if section else ""
        updates = {}
        for field in fields:
            startup_value = getattr(active, field)
            if startup_value != getattr(new, field):
                restart_required.append(f"{prefix}{field}")
                updates[field] = startup_value
        return new.model_copy(update=updates) if updates else new

    with _settings_lock:
        active = get_settings()
        cogs = {
            name: keep_startup_values(
                getattr(active.cogs, name),
                getattr(candidate.cogs, name),
                f"cogs.{name}",
                "enabled",
                *_COG_STARTUP_FIELDS.get(name, ()),
            )
            for name in CogSettings.model_fields
        }
        updated = candidate.model_copy(
            update={
                "config_file": active.config_file,
                "cogs": candidate.cogs.model_copy(update=cogs),
                "files": keep_startup_values(active.files, candidate.files, "files", "database", "scheduled_posts"),
                "logging": keep_startup_values(
                    active.logging, candidate.logging, "logging", "logger_name", "log_location", "debug_log_location"
                ),
                "markov": keep_startup_values(
                    active.markov,
                    candidate.markov,
                    "markov",
                    "current_chain_location",
                    "enable_pregen_sentences",
                    "compile_chain",
                    *(() if allow_markov_switch else ("on_the_fly",)),
                ),
            }
        )
        updated = keep_startup_values(active, updated, "", "keys")
        changed = updated != active
        if changed:
            _active_settings = updated
    return changed, restart_required
