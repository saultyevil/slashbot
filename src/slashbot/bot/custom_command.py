from collections.abc import Callable, Coroutine
from typing import Any

from disnake import ApplicationCommandInteraction
from disnake.ext import commands

from slashbot.settings import get_settings


def slash_command_with_cooldown(
    *,
    rate: int | None = None,
    per: float | None = None,
    **kwargs,  # noqa: ANN003
) -> Callable[[Callable[..., Coroutine[Any, Any, Any]]], commands.InvokableSlashCommand]:
    """Add a cooldown and slash command functionality to a function.

    Parameters
    ----------
    rate : int | None
        Number of uses allowed per interval. Defaults to the configured cooldown rate.
    per : float | None
        Cooldown interval in seconds. Defaults to the configured standard interval.
    **kwargs : Any
        Additional keyword arguments to pass to the slash_command decorator.

    Returns
    -------
    Callable[[Callable[..., Coroutine[Any, Any, Any]]], commands.InvokableSlashCommand]
        Decorator that creates a slash command.

    """

    def command_cooldown(_interaction: ApplicationCommandInteraction) -> commands.Cooldown:
        cooldown_settings = get_settings().cooldown
        return commands.Cooldown(
            rate if rate is not None else cooldown_settings.rate,
            per if per is not None else cooldown_settings.standard,
        )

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
        func = commands.dynamic_cooldown(command_cooldown, commands.BucketType.user)(func)
        return commands.slash_command(**kwargs)(func)

    return decorator
