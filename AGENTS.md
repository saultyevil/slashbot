# Repository Guidelines

## Project Structure

Slashbot is a Python Discord bot built with Disnake. The CLI lives in `src/slashbot/cli/`, and feature packages live in `src/slashbot/cogs/`. Follow the existing `__init__.py` setup pattern when adding a cog. SQLAlchemy models and database access live in `src/slashbot/database/`, with Alembic revisions in `migrations/versions/`. Tests live in `tests/`. Bot assets, prompts, and Markov training data live in `data/`. Container files are in `docker/`, and maintenance scripts are in `scripts/`.

## Build, Run, and Check

Use Python 3.13, as pinned in `.python-version`, and run these commands from the repository root.

- `uv sync` installs project and development dependencies.
- `uv run slashbot --debug` runs the bot locally with cog reloading.
- `docker compose up --build` builds and runs the container.
- `uv run ruff check src tests` checks lint. `uv run ruff format --check src tests` checks formatting.
- `uv run alembic upgrade head` upgrades the database selected in `alembic.ini`. Apply migrations before restarting a deployment with schema changes. Docker startup does not run them.

## Coding Style

Use four spaces, double quotes, and Ruff's 120-column formatting. Use `snake_case` for modules and functions and `PascalCase` for classes. Follow the surrounding code's type hints. Keep blocking I/O off the Discord event loop.

Write NumPy-style docstrings and follow the repository's Ruff rules. End a multi-line docstring with a blank line before its closing `"""`. In functions and methods, put the first line of code immediately after the closing `"""` with no intervening blank line.

## Testing

Use pytest and pytest-asyncio. Place tests in `tests/test_*.py`, name cases `test_*`, and mark async cases with `@pytest.mark.asyncio`. Reuse the temporary SQLite fixture in `tests/conftest.py` for database tests. Run `uv run pytest -q` for the suite or `uv run pytest -q tests/test_media_tracker.py` for a focused check. Some chat and LLM tests call Anthropic and require credentials and network access. The project has no configured coverage minimum.

## Commits and Pull Requests

Recent commits use short, action-oriented subjects such as `fix markov tests to reflect new behaviour`. In PRs, describe the behavior change and how you verified it. Link an issue when one exists, note migration or configuration steps when relevant, and include a screenshot for visible Discord changes when it helps reviewers.

## Configuration

Use `bot-config.toml` for settings or set `BOT_CONFIG` to select a different file. Keep tokens and API keys in the local `.env` file and out of commits.
