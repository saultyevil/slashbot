"""Text generation AI chatbot."""

from slashbot.bot.custom_bot import CustomInteractionBot
from slashbot.cogs.chatbot.cog import ChatBot
from slashbot.settings import get_settings


def setup(bot: CustomInteractionBot) -> None:
    """Set up the entry function for load_extensions().

    Parameters
    ----------
    bot : CustomInteractionBot
        The bot to pass to the cog.

    """
    if not get_settings().cogs.chatbot.enabled:
        bot.log_warning("%s has been disabled in the configuration file", ChatBot.__cog_name__)
        return
    try:
        bot.add_cog(ChatBot(bot))
    except Exception:  # noqa: BLE001
        bot.log_exception("Failed to initialise %s cog", ChatBot.__cog_name__)
