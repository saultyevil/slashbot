from collections.abc import Callable, Coroutine
from typing import Any

from disnake import ApplicationCommandInteraction
from disnake.ext import commands

from slashbot.settings import get_settings


def _command_cooldown(_interaction: ApplicationCommandInteraction) -> commands.Cooldown:
    settings = get_settings().cooldown
    return commands.Cooldown(settings.rate, settings.standard)


def slash_command_with_cooldown(
    **kwargs,  # noqa: ANN003
) -> Callable[[Callable[..., Coroutine[Any, Any, Any]]], commands.InvokableSlashCommand]:
    """Add a cooldown and slash command functionality to a function.

    Parameters
    ----------
    **kwargs : Any
        Additional keyword arguments to pass to the slash_command decorator.

    Returns
    -------
    Callable[[Callable[..., Coroutine[Any, Any, Any]]], Coroutine[Any, Any, Any]]
        Decorated function.

    """

    def decorator(func: Callable[..., Coroutine[Any, Any, Any]]) -> commands.InvokableSlashCommand:
        """Decorate a function with cooldown and slash command functionality.

        Parameters
        ----------
        func : Callable[..., Coroutine[Any, Any, Any]]
            Function to decorate.

        Returns
        -------
        commands.InvokableSlashCommand
            Decorated function.

        """
        func = commands.dynamic_cooldown(_command_cooldown, commands.BucketType.user)(func)
        return commands.slash_command(**kwargs)(func)

    return decorator
