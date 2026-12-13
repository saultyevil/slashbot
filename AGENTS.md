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

Use four spaces, double quotes, and Ruff's 120-column formatting. Use `snake_case` for modules and functions and `PascalCase` for classes. Follow the surrounding code's type hints and docstring style. Keep blocking I/O off the Discord event loop.

## Testing

Use pytest and pytest-asyncio. Place `test_*.py` modules in the relevant directory under `tests/`: `cogs/`, `database/`, `llm/`, or `markov/`. Keep tests for cogs with several test modules in a dedicated subdirectory, such as `tests/cogs/chatbot/`. Name cases `test_*` and mark async cases with `@pytest.mark.asyncio`. Reuse the temporary SQLite fixture in `tests/conftest.py` for database tests. Run `uv run pytest -q` for the suite or `uv run pytest -q tests/cogs/test_media_tracker.py` for a focused check. Some chat and LLM tests call Anthropic and require credentials and network access. The project has no configured coverage minimum.

## Feature Development

Start every new feature on its own branch from the latest `dev`. Fetch `origin` and update your local `dev` before creating the feature branch. Keep the feature on that branch until the user explicitly asks you to merge it back into `dev`.

## Commits and Pull Requests

Recent commits use short, action-oriented subjects such as `fix markov tests to reflect new behaviour`. In PRs, describe the behavior change and how you verified it. Link an issue when one exists, note migration or configuration steps when relevant, and include a screenshot for visible Discord changes when it helps reviewers.

## Configuration

Use `bot-config.toml` for settings or set `BOT_CONFIG` to select a different file. Keep tokens and API keys in the local `.env` file and out of commits.
