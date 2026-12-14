# Slashbot

Slashbot is a Discord bot using Disnake. It is designed to work in only a few servers, so there are some hardcoded
values here and there.

## Deployment

Slashbot runs in Docker on Python 3.15.3. On a Raspberry Pi 4, use a 64-bit operating system for the ARM64 image.
Once you have configured the required API keys in `.env`, build and launch Slashbot:

```bash
docker compose up --build
```

## Configuration reload

In normal and debug mode, Slashbot watches `bot-config.toml` or the file selected by `BOT_CONFIG` at startup.
After a valid save, runtime settings such as chatbot response chances and token limits, media notification channels,
and cooldown exemptions take effect the next time they are read. Existing per-user cooldown buckets retain their
rate and period until they expire. If the file is missing, invalid, or unreadable, Slashbot logs the problem and
keeps the last working configuration until a valid save.

### Settings that require a restart

- `BOT_CONFIG` selects the configuration file at startup.
- `cogs.<name>.enabled` controls whether each cog is enabled.
- The entire `[keys]` section covers Discord tokens (`keys.run_token`, `keys.development_token`) and API keys
  (`keys.claude`, `keys.gemini`, `keys.google`, `keys.openai`, `keys.openweathermap`, `keys.wolframalpha`).
  Changes to the environment variables that supply these values also require a restart.
- `files.database` and `cogs.message_archive.database_location` select the bot and message archive databases.
- `files.scheduled_posts` selects the scheduled-post file.
- `logging.logger_name`, `logging.log_location`, and `logging.debug_log_location` configure the logger and log files.
- `markov.current_chain_location` selects the Markov chain file.
- `cogs.markov.update_hour` and `cogs.markov.update_minute` set the Markov training schedule.
- `cogs.reminders.check_period` and `cogs.media_tracker.update_interval` set the background check intervals.
- `cogs.chatbot.default_model` and `cogs.chatbot.default_chat_prompt` set the chatbot defaults.
- `cogs.spelling.servers` and `cogs.spelling.custom_dictionary` configure spelling checks.

When a save includes both kinds of settings, Slashbot applies the live changes and logs which settings require a restart.

## Development

The development environment uses Python 3.15.3, as pinned in `.python-version`. Use a current version of uv and run
`uv sync` to set it up.

Slashbot can be run in a debug mode with additional logging and automatic cog reloading when a change is detected.
This is enabled with the `--debug` flag, e.g.:

```bash
uv run slashbot --debug
```

To launch Slashbot in a container in debug mode, use:

```bash
DEBUG=true docker compose up
```

To train Markov chains from an existing message archive, pass the database and output directory to the training
script. The script runs without bot configuration or API keys.

```bash
uv run python scripts/markov/generate_chain.py /path/to/messages.db /path/to/output
```
