"""Commands for managing daily countdowns."""

from slashbot.bot.custom_bot import CustomInteractionBot
from slashbot.cogs.countdowns.cog import Countdowns
from slashbot.settings import get_settings


def setup(bot: CustomInteractionBot) -> None:
    """Register the countdown cog when enabled.

    Parameters
    ----------
    bot : CustomInteractionBot
        Bot instance that will own the cog.

    """
    if not get_settings().cogs.countdowns.enabled:
        bot.log_warning("%s has been disabled in the configuration file", Countdowns.__cog_name__)
        return
    bot.add_cog(Countdowns(bot))
