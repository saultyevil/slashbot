"""Modified InteractionBot class."""

import asyncio
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from disnake.ext.commands import InteractionBot

from slashbot.bot.custom_cog import CustomCog
from slashbot.database import DatabaseSQL, DeclarativeBase
from slashbot.logger import Logger
from slashbot.markov import MarkovGeneratorType, MarkovTextGenerator
from slashbot.settings import get_settings
from slashbot.watchers import watch_settings


class CustomInteractionBot(InteractionBot, Logger):
    """InteractionBot class for Slashbot.

    This is a modified version of disnake.ext.commands.InteractionBot.
    """

    def __init__(
        self,
        *,
        enable_markov_cache: bool = False,
        markov_generator: MarkovTextGenerator | None = None,
        load_markov: Callable[[MarkovGeneratorType], tuple[MarkovTextGenerator, bool]] | None = None,
        settings_path: Path | None = None,
        **kwargs: Any,
    ) -> None:
        """Initialise the bot.

        Parameters
        ----------
        enable_markov_cache : bool, optional
            Whether to enable automatic Markov sentence generation.
        markov_generator : MarkovTextGenerator | None, optional
            The Markov generator shared by all cogs.
        load_markov : Callable[[MarkovGeneratorType], tuple[MarkovTextGenerator, bool]] | None
            Load a replacement Markov generator and its cache setting on configuration changes.
        settings_path : Path | None, optional
            The startup configuration file to watch for changes. ``None`` disables watching.
        **kwargs : Any
            The keyword arguments to pass to the parent class.

        """
        super().__init__(**kwargs)
        Logger.__init__(self)
        self.cleanup_functions = []
        self.times_connected = 0
        self._settings_path = settings_path
        self._load_markov = load_markov
        self.db = DatabaseSQL(get_settings().files.database, DeclarativeBase)
        self.markov_generator = markov_generator
        self.use_markov_cache = bool(
            enable_markov_cache and markov_generator and markov_generator.type == MarkovGeneratorType.ON_THE_FLY
        )
        self.log_debug("Created bot instance; markov cache=%s", self.use_markov_cache)
        if markov_generator:
            self.log_info(
                "Automatic Markov sentence generation is %s",
                "enabled" if self.use_markov_cache else "disabled",
            )

    async def start(self, token: str, *, reconnect: bool = True, ignore_session_start_limit: bool = False) -> None:
        """Connect to Discord and run the settings watcher until the bot stops.

        The watcher stays active across reconnects when a settings path is configured.

        Parameters
        ----------
        token : str
            The Discord bot token used to log in.
        reconnect : bool, optional
            Whether Disnake should attempt to reconnect after a connection failure.
        ignore_session_start_limit : bool, optional
            Whether Disnake should bypass its gateway session start limit check.

        """
        watcher = None
        if self._settings_path is not None:
            watcher = asyncio.create_task(
                watch_settings(
                    self._settings_path,
                    prepare_markov_switch=self._prepare_markov_switch if self._load_markov is not None else None,
                )
            )
        try:
            await super().start(token, reconnect=reconnect, ignore_session_start_limit=ignore_session_start_limit)
        finally:
            if watcher is not None:
                # Disnake also cancels pending tasks when its event loop shuts down.
                if not watcher.cancelling():
                    watcher.cancel()
                await asyncio.gather(watcher, return_exceptions=True)

    async def _prepare_markov_switch(self, mode: MarkovGeneratorType) -> Callable[[], None]:
        """Load a new Markov model off the event loop.

        Parameters
        ----------
        mode : MarkovGeneratorType
            The generation mode to load.

        Returns
        -------
        Callable[[], None]
            Callback to activate the loaded model and reset the seed caches.

        """
        loader = self._load_markov
        assert loader is not None
        generator, enable_cache = await asyncio.to_thread(loader, mode)

        def activate() -> None:
            """Publish the loaded Markov model and invalidate old seed caches."""
            self.markov_generator = generator
            self.use_markov_cache = enable_cache and generator.type == MarkovGeneratorType.ON_THE_FLY
            for cog in self.cogs.values():
                if isinstance(cog, CustomCog):
                    cog.reset_markov_cache()
            self.log_info("Switched Markov generation to %s", generator.type)

        return activate

    def add_function_to_cleanup(self, message: str | None, function: Callable, args: Iterable[Any]) -> None:
        """Add a function to the cleanup list.

        Parameters
        ----------
        message: str
            A message to print when running the function
        function: callable
            The function to add to the cleanup routine.
        args: iterable | None
            The arguments to pass to the function.

        """
        self.cleanup_functions.append({"message": message, "function": function, "args": args})

    async def close(self) -> None:
        """Clean up things on close."""
        self.log_info("Shutting down bot; running %d cleanup functions", len(self.cleanup_functions))
        try:
            for function in self.cleanup_functions:
                if function["message"]:
                    self.log_info("%s", function["message"])
                if function["args"]:
                    await function["function"](*function["args"])
                else:
                    await function["function"]()
        finally:
            try:
                await super().close()
            finally:
                await self.db.engine.dispose()
        self.log_info("Bot shutdown complete")

    async def initialise_database(self) -> None:
        """Initialise the database.

        This will create the database if it does not exist, and create the
        tables if they do not exist.

        """
        await self.db.init()
        self.log_info("Bot database ready")
