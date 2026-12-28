"""Configure and run the Discord bot.

This script will create a modified InteractionBot class and run it depending on
command line arguments. This script is typically called inside the root
directory of the repository or within the provided docker compose.

Disnake is used as the API client.
"""

import argparse
import asyncio
import datetime
import logging
import sys
import time
import tomllib
import traceback
from collections.abc import Callable
from pathlib import Path
from typing import Any

import disnake
from disnake.ext import commands
from pydantic import ValidationError

from slashbot.bot.custom_bot import CustomInteractionBot
from slashbot.logger import setup_logging
from slashbot.markov import MarkovGeneratorType, MarkovTextGenerator
from slashbot.settings import get_settings

LAUNCH_TIME = time.time()


class Slashbot:
    """Main class for running the bot."""

    def parse_args(self) -> argparse.Namespace:
        """Parse command line arguments for the bot.

        Returns
        -------
        argparse.Namespace
            The parsed command line arguments.

        """
        parser = argparse.ArgumentParser()
        parser.add_argument(
            "--debug",
            help="Launch the bot in development mode, which enables debug logging, cog reloading and disables automated markov generation",
            action="store_true",
        )
        parser.add_argument(
            "--on-the-fly-markov",
            help="Use on-the-fly markov sentence generation instead of pre-generated markov sentences",
            default=False,
            action="store_true",
            dest="on_the_fly_markov",
        )
        parser.add_argument(
            "--enable-markov-cache",
            help="Enable markov sentence pre-generation to cache sentences for certain seed words",
            action="store_true",
            dest="enable_markov_cache",
            default=False,
        )
        return parser.parse_args()

    def create_on_ready(self, bot: CustomInteractionBot) -> Callable:
        """Closure for the on_ready event.

        Parameters
        ----------
        bot : SlashbotInterationBot
            The bot.

        """

        async def on_ready() -> None:
            bot.times_connected += 1

            if bot.times_connected == 1:
                bot.log_info("Logged in as %s in the current servers:", bot.user)
                for n_server, server in enumerate(bot.guilds):
                    bot.log_info("\t%d). %s (%d)", n_server, server.name, server.id)
                bot.log_info("Started in %.2f seconds", time.time() - LAUNCH_TIME)
            else:
                bot.log_info("Bot reconnected")

            bot.log_info("Available cogs: %s", sorted(bot.cogs))

        return on_ready

    def create_on_error(self, bot: CustomInteractionBot) -> Callable:
        """Closure for on_error event.

        Parameters
        ----------
        bot : SlashbotInterationBot
            The bot.

        """

        async def on_error(_event: Any, *_args: Any, **_kwargs: Any) -> None:
            bot.log_exception("on_error:")

        return on_error

    def create_on_slash_command_error(self, bot: CustomInteractionBot) -> Callable:
        """Closure for on_slash_command_error event.

        Parameters
        ----------
        bot : SlashbotInterationBot
            The bot.

        """

        async def on_slash_command_error(inter: disnake.ApplicationCommandInteraction, error: Exception) -> None:
            stack = traceback.format_exception(type(error), error, error.__traceback__)
            bot.log_error("The command %s failed with error: %s", inter.application_command.name, "".join(stack))

            # Delete the original response if it's older than 2.5 seconds and respond
            # to the follow up instead
            time_since_created = datetime.datetime.now(datetime.UTC) - inter.created_at
            if time_since_created > datetime.timedelta(seconds=2.5):
                respond_to = inter.followup.send
            else:
                respond_to = inter.response.send_message

            if isinstance(error, commands.errors.CommandOnCooldown):
                await respond_to("This command is on cooldown for you.", ephemeral=True)
            if isinstance(error, disnake.NotFound):
                await respond_to("Failed to communicate with the Discord API.", ephemeral=True)

        return on_slash_command_error

    def initialise_bot(self, args: argparse.Namespace) -> CustomInteractionBot:
        """Initialise the bot instance.

        Choose the Markov generation mode from configuration and launch flags.
        Use a Markov generator that returns an error message if the selected data file is missing.

        Parameters
        ----------
        args : argparse.Namespace
            The command line arguments.

        Returns
        -------
        CustomInteractionBot
            The initialised bot instance.

        """
        intents = disnake.Intents.default()
        intents.message_content = True
        intents.messages = True
        intents.members = True

        settings = get_settings()
        on_the_fly_markov = settings.markov.on_the_fly or args.on_the_fly_markov

        def load_markov(mode: MarkovGeneratorType, *, allow_missing: bool = False) -> tuple[MarkovTextGenerator, bool]:
            """Load the selected model using the startup configuration.

            Parameters
            ----------
            mode : MarkovGeneratorType
                The generation mode to load.
            allow_missing : bool
                Allow the generator to start with error replies if the selected data file is missing.

            Returns
            -------
            tuple[MarkovTextGenerator, bool]
                The generator and whether to cache its seeded replies.

            """
            on_the_fly = mode == MarkovGeneratorType.ON_THE_FLY
            generator = MarkovTextGenerator(
                settings.markov.current_chain_location if on_the_fly else Path("data/markov/markov-sentences.json"),
                compile_chain=settings.markov.compile_chain,
                retain_uncompiled_chain=False,
                allow_missing=allow_missing,
            )
            cache_requested = args.enable_markov_cache or (
                settings.markov.enable_pregen_sentences
                and (settings.markov.on_the_fly or (on_the_fly and not args.on_the_fly_markov))
            )
            return generator, cache_requested

        mode = MarkovGeneratorType.ON_THE_FLY if on_the_fly_markov else MarkovGeneratorType.PREGEN
        markov_generator, enable_markov_cache = load_markov(mode, allow_missing=True)

        bot = CustomInteractionBot(
            enable_markov_cache=enable_markov_cache,
            markov_generator=markov_generator,
            load_markov=None if args.on_the_fly_markov else load_markov,
            intents=intents,
            reload=bool(args.debug),
            settings_path=Path(settings.config_file),
        )

        if args.debug:
            bot.set_log_level(logging.DEBUG)

        bot.log_info(
            "Initializing bot: debug=%s on_the_fly_markov=%s markov_cache=%s",
            args.debug,
            on_the_fly_markov,
            bot.use_markov_cache,
        )
        bot.log_info("Config file: %s", settings.config_file)

        cogs_path = Path(__file__).parent.parent / "cogs"
        cogs_to_load = sorted([d.stem for d in cogs_path.iterdir() if d.is_dir() and not d.stem.startswith("_")])
        bot.log_debug("Looking for cog entry points in: %s", cogs_to_load)

        for cog_directory in cogs_to_load:
            module = f"slashbot.cogs.{cog_directory}"
            try:
                bot.load_extension(module)
            except commands.errors.NoEntryPointError:
                bot.log_error("No entry point found for cog %s", module)
                continue
            except Exception:  # noqa: BLE001
                bot.log_exception("Failed to load cog extension %s", module)
                continue
            bot.log_info("Loaded cog extension %s", module)

        bot.add_listener(self.create_on_ready(bot))
        bot.add_listener(self.create_on_error(bot))
        bot.add_listener(self.create_on_slash_command_error(bot))

        event_loop = asyncio.get_event_loop()
        event_loop.run_until_complete(bot.initialise_database())
        bot.log_debug("Registered %d cogs and listeners", len(bot.cogs))

        for cog in bot.cogs.values():
            if args.debug:
                cog.set_log_level(logging.DEBUG)  # type: ignore

        return bot

    def run(self) -> int:
        """Run Slashbot."""
        args = self.parse_args()
        try:
            settings = get_settings()
        except (OSError, tomllib.TOMLDecodeError, ValidationError) as exc:
            print(f"Failed to load bot configuration: {exc}", file=sys.stderr)  # noqa: T201
            return 1
        setup_logging()
        bot = self.initialise_bot(args)

        try:
            if args.debug:
                bot.run(settings.keys.development_token)
            else:
                bot.run(settings.keys.run_token)
        except TypeError:
            bot.log_error("No Discord token provided.")
            return 1

        return 0


def entry_point() -> int:
    """Entry point for the Slashbot CLI command."""
    bot = Slashbot()
    return bot.run()


if __name__ == "__main__":
    sys.exit(entry_point())
