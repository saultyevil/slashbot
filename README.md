# Slashbot

Slashbot is a Discord bot using Disnake. It is designed to work in only a few servers, so there are some hardcoded
values here and there.

## Deployment

Slashbot runs in Docker on Python 3.15.3. On a Raspberry Pi 4, use a 64-bit operating system for the ARM64 image.
Once you have configured the required API keys in `.env`, build and launch Slashbot:

```bash
docker compose up --build
```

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
