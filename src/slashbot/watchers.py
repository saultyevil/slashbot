import asyncio
import time
from collections.abc import Callable
from pathlib import Path

from watchdog.events import FileSystemEvent, FileSystemEventHandler, PatternMatchingEventHandler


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


class PromptDirectoryWatcher(PatternMatchingEventHandler):
    """Notify the bot's event loop when selectable preset files change."""

    def __init__(self, loop: asyncio.AbstractEventLoop, on_change: Callable[[], None]) -> None:
        """Initialise the watcher for YAML preset files."""
        super().__init__(patterns=["*.yaml"], ignore_directories=True, case_sensitive=True)
        self.loop = loop
        self.on_change = on_change

    def on_any_event(self, event: FileSystemEvent) -> None:
        """Forward changes to matching source or destination paths.

        Parameters
        ----------
        event : FileSystemEvent
            The Watchdog event for a matching YAML file.

        """
        # Reading the files during a reload can generate open and read-close events.
        if event.event_type in {"created", "modified", "moved", "deleted", "closed"}:
            self.loop.call_soon_threadsafe(self.on_change)
