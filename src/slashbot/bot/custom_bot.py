"""Modified InteractionBot class."""

from collections.abc import Callable, Iterable
from typing import Any

from disnake.ext.commands import InteractionBot

from slashbot.database import DatabaseSQL, DeclarativeBase
from slashbot.logger import Logger
from slashbot.markov import MarkovGeneratorType, MarkovTextGenerator
from slashbot.settings import get_settings


class CustomInteractionBot(InteractionBot, Logger):
    """InteractionBot class for Slashbot.

    This is a modified version of disnake.ext.commands.InteractionBot.
    """

    def __init__(
        self,
        *,
        enable_markov_cache: bool = False,
        markov_generator: MarkovTextGenerator | None = None,
        **kwargs: Any,
    ) -> None:
        """Initialise the bot.

        Parameters
        ----------
        enable_markov_cache: bool
            Whether or not to enable automatic Markov sentence generation,
            default is False.
        markov_generator: MarkovTextGenerator | None
            The Markov generator shared by all cogs, default is None.
        **kwargs : int
            The keyword arguments to pass to the parent class.

        """
        super().__init__(**kwargs)
        Logger.__init__(self)
        self.cleanup_functions = []
        self.times_connected = 0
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
