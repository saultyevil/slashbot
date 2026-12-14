"""Watch files used by Slashbot and notify the bot when they change."""

import asyncio
import time
import tomllib
from collections.abc import Callable
from glob import escape
from pathlib import Path

from pydantic import ValidationError
from watchdog.events import FileSystemEvent, FileSystemEventHandler, PatternMatchingEventHandler
from watchdog.observers import Observer

from slashbot.logger import Logger
from slashbot.settings import Settings, apply_settings

_SETTINGS_DEBOUNCE_SECONDS = 0.2


class ScheduledPostWatcher(FileSystemEventHandler):
    """Notify the bot's event loop when the scheduled posts file changes."""

    def __init__(self, path: Path, loop: asyncio.AbstractEventLoop, on_change: Callable[[], None]) -> None:
        """Initialise the watcher."""
        super().__init__()
        self.path = path
        self.loop = loop
        self.on_change = on_change
        self.last_restart_time = float("-inf")

    def on_modified(self, event: FileSystemEvent) -> None:
        """Reload the posts on file modify.

        Parameters
        ----------
        event : FileSystemEventHandler
            The event to check.

        """
        if event.src_path != str(self.path):
            return
        now = time.monotonic()
        if now - self.last_restart_time < 2:  # Prevent multiple triggers within 2s  # noqa: PLR2004
            return
        self.last_restart_time = now
        self.loop.call_soon_threadsafe(self.on_change)


class FileChangeWatcher(PatternMatchingEventHandler):
    """Notify the bot's event loop when matched files change."""

    def __init__(self, loop: asyncio.AbstractEventLoop, on_change: Callable[[], None], *, pattern: str) -> None:
        """Initialise the watcher for the given path pattern.

        Parameters
        ----------
        loop : asyncio.AbstractEventLoop
            The bot's event loop on which to run the callback.
        on_change : Callable[[], None]
            The callback to schedule when a matching file changes.
        pattern : str
            The case-sensitive glob pattern for matching file paths.

        """
        super().__init__(patterns=[pattern], ignore_directories=True, case_sensitive=True)
        self.loop = loop
        self.on_change = on_change

    def on_any_event(self, event: FileSystemEvent) -> None:
        """Forward changes to matching source or destination paths.

        Parameters
        ----------
        event : FileSystemEvent
            The Watchdog event for a matching file.

        """
        # Reading the files during a reload can generate open and read-close events.
        if event.event_type in {"created", "modified", "moved", "deleted", "closed"}:
            self.loop.call_soon_threadsafe(self.on_change)


class PromptDirectoryWatcher(FileChangeWatcher):
    """Notify the bot's event loop when selectable preset files change."""

    def __init__(self, loop: asyncio.AbstractEventLoop, on_change: Callable[[], None]) -> None:
        """Initialise the watcher for YAML preset files.

        Parameters
        ----------
        loop : asyncio.AbstractEventLoop
            The bot's event loop on which to run the callback.
        on_change : Callable[[], None]
            The callback to schedule when a preset file changes.

        """
        super().__init__(loop, on_change, pattern="*.yaml")


async def watch_settings(path: Path) -> None:
    """Watch the startup configuration file until the bot stops.

    Group filesystem events from the same save before reloading. Keep the
    active settings if the file cannot be read or validated.

    Parameters
    ----------
    path : Path
        The absolute configuration path selected at startup.

    """
    logger = Logger()
    changed = asyncio.Event()
    observer = Observer()
    handler = FileChangeWatcher(asyncio.get_running_loop(), changed.set, pattern=escape(str(path)))

    def start_observer() -> None:
        """Register the parent directory and start the Watchdog observer."""
        observer.schedule(handler, str(path.parent))
        observer.start()

    startup = asyncio.create_task(asyncio.to_thread(start_observer))
    try:
        try:
            await asyncio.shield(startup)
        except (OSError, RuntimeError):
            logger.log_warning("Could not watch bot configuration at %s", path)
            return

        # Catch any save between the startup read and the observer becoming ready.
        changed.set()
        while True:
            await changed.wait()
            while changed.is_set():
                changed.clear()
                try:
                    await asyncio.wait_for(changed.wait(), timeout=_SETTINGS_DEBOUNCE_SECONDS)
                except TimeoutError:
                    break
            await _reload_settings(path, logger, changed)
    finally:
        # A cancelled await cannot interrupt Observer.start() in its thread.
        await asyncio.gather(startup, return_exceptions=True)
        if observer.is_alive():
            await asyncio.to_thread(observer.stop)
            await asyncio.to_thread(observer.join)


async def _reload_settings(path: Path, logger: Logger, changed: asyncio.Event) -> None:
    """Read and apply a configuration update.

    Retain the active settings if the read fails or a newer save is pending.

    Parameters
    ----------
    path : Path
        The absolute path to the configuration file.
    logger : Logger
        The bot logger used to report reload outcomes and settings that require a restart.
    changed : asyncio.Event
        The event set by the file watcher when another change arrives during the read.

    """
    try:
        candidate = await asyncio.to_thread(Settings.from_toml, path)
    except (tomllib.TOMLDecodeError, UnicodeDecodeError):
        logger.log_warning("Could not reload bot configuration at %s: invalid TOML", path)
    except ValidationError:
        logger.log_warning("Could not reload bot configuration at %s: invalid settings", path)
    except OSError:
        logger.log_warning("Could not reload bot configuration at %s: file could not be read", path)
    else:
        if changed.is_set():
            return
        applied, restart_required = apply_settings(candidate)
        if applied:
            logger.log_info("Reloaded bot configuration from %s", path)
        if restart_required:
            logger.log_warning("Restart required to apply settings: %s", ", ".join(restart_required))
