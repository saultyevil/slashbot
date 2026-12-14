# Repository Guidelines

## Project Overview

Slashbot is a Python Discord bot built with Disnake. Features are delivered as cogs, with optional LLM-backed behaviour (Anthropic, Gemini and OpenAI clients) and a SQLite database accessed through SQLAlchemy.

- **Language:** Python 3.15.3 (pinned in `.python-version`)
- **Framework:** Disnake
- **Package manager:** [uv](https://docs.astral.sh/uv/)
- **Database:** SQLite, with SQLAlchemy models and Alembic migrations

## Project Structure

```
src/slashbot/
    bot/            # Custom bot, cog, command and type base classes
    cli/            # CLI entry point (`slashbot`)
    cogs/           # One package per feature (admin, chatbot, markov, media_tracker, weather, ...)
    database/       # SQLAlchemy models and database access
    llm/            # LLM abstraction: clients/ (claude, gemini, openai), prompts, models
    settings.py     # Configuration loading (bot-config.toml / BOT_CONFIG)
migrations/versions/  # Alembic revisions
tests/              # cogs/, database/, llm/, markov/, plus shared fixtures in conftest.py
data/               # Bot assets: prompts/, markov/, images/, videos/, text/, SQLite databases
docker/             # Dockerfile and entrypoint
scripts/            # Maintenance scripts (e.g. Markov chain generation)
docs/               # Documentation
```

Follow the existing `__init__.py` setup pattern when adding a cog. Each cog is a package under `src/slashbot/cogs/`, usually containing `__init__.py` and `cog.py`, plus helper modules for larger features (see `chatbot/` and `media_tracker/`).

## Build, Run, and Check

Use the Python version pinned in `.python-version` and run these commands from the repository root.

- `uv sync` installs project and development dependencies.
- `uv run slashbot --debug` runs the bot locally with cog reloading.
- `docker compose up --build` builds and runs the container.
- `uv run ruff check src tests` checks lint. `uv run ruff format --check src tests` checks formatting.
- `uv run pytest -q` runs the test suite.
- `uv run alembic upgrade head` upgrades the database selected in `alembic.ini`. Apply migrations before restarting a deployment with schema changes. Docker startup does not run them.
- `uv run alembic revision --autogenerate -m "message"` creates a new migration after changing models.

## Before You Finish a Task

Always run these and make sure they pass:

1. `uv run ruff format src tests`
2. `uv run ruff check src tests`
3. `uv run pytest -q` (or a focused subset; see Testing)

If you changed models in `src/slashbot/database/`, add an Alembic migration and mention it in your summary.

Review the docstrings of every function and method you added or changed, including private and nested helpers.
Check each docstring against its signature and behaviour. Ruff can miss absent sections on private helpers.

## Coding Style

Use four spaces, double quotes, and Ruff's 120-column formatting. Use `snake_case` for modules and functions and `PascalCase` for classes. Follow the surrounding code's type hints.

- Add type hints to new public functions, methods and attributes.
- Prefer `pathlib.Path` over `os.path`, and f-strings over other formatting styles.
- Use the project logger (`src/slashbot/logger.py`) rather than `print`.
- Use British English in comments, docstrings and documentation (for example, "initialise", "behaviour").
- Keep blocking I/O off the Discord event loop. Use async APIs or run blocking work in an executor.
- Keep functions small and focused.

### Docstrings

Use NumPy-style docstrings for new functions and methods, including private (`_name`), nested and async helpers.
Update the docstring when changing an existing function or method. Start with a short imperative summary, then
add the applicable sections below, separated from the summary by a blank line.

- `Parameters` documents every argument other than `self` or `cls`, with its name, type and purpose.
- `Returns` documents non-`None` return values with their types and meaning. Use `Yields` for generators.
- `Raises` documents exceptions callers are expected to handle.

A one-line summary is sufficient when no section applies and it fully describes the behaviour.

## Reuse Existing Functionality

Before implementing a feature, search the codebase and the declared dependencies (`pyproject.toml`) for functionality that can be reused, extended or adapted. Do not write a new mechanism when the project already has one.

- Search for related terms (`rg`/`grep` for imports, function names and keywords) and read how similar features are built, for example in other cogs, `src/slashbot/watchers.py` or the `llm/` package.
- Check which libraries are already in use before reaching for a new library or hand-rolling an implementation. For instance, directory and file change detection should use the `watchdog` library that the bot already uses, not a new polling or comparison routine.
- Prefer extending an existing helper, base class or module over duplicating its logic. If the existing code almost fits, make a small, backwards-compatible change to it rather than writing a parallel version.
- If you decide that nothing existing is suitable, say why in your summary.

## Architecture Rules

- Build cogs on the base classes in `src/slashbot/bot/` rather than using Disnake's classes directly.
- Keep database access in `src/slashbot/database/`; cogs should not build raw SQL.
- Keep provider-specific code inside `src/slashbot/llm/clients/`. Cogs should talk to the LLM layer, not to vendor SDKs directly.
- Read configuration through `settings.py`; do not read `bot-config.toml` or environment variables ad hoc elsewhere.
- Store prompts as YAML under `data/prompts/` rather than hard-coding long prompt strings in Python.
- Keep timestamps timezone-aware and in UTC unless a feature specifically needs local time.

## Testing

Use pytest and pytest-asyncio. Place `test_*.py` modules in the relevant directory under `tests/`: `cogs/`, `database/`, `llm/`, or `markov/`. Keep tests for cogs with several test modules in a dedicated subdirectory, such as `tests/cogs/chatbot/`. Name cases `test_*` and mark async cases with `@pytest.mark.asyncio`. Reuse the temporary SQLite fixture in `tests/conftest.py` for database tests.

Run `uv run pytest -q` for the suite or `uv run pytest -q tests/cogs/test_media_tracker.py` for a focused check. Some chat and LLM tests call Anthropic and require credentials and network access. The project has no configured coverage minimum.

- Add or update tests for every behaviour change and bug fix.
- Prefer `@pytest.mark.parametrize` over copy-pasted cases.
- Do not point tests at the real databases in `data/`; use the temporary fixture.
- If a test needs network access or credentials, say so in your summary rather than silently skipping it.

## Feature Development

Start every new feature on its own branch from the latest `dev`. Fetch `origin` and update your local `dev` before creating the feature branch. Keep the feature on that branch until the user explicitly asks you to merge it back into `dev`.

## Commits and Pull Requests

Recent commits use short, action-oriented subjects such as `fix markov tests to reflect new behaviour`. Keep commits small and focused, and do not mix refactoring with behaviour changes.

In PRs, describe the behaviour change and how you verified it. Link an issue when one exists, note migration or configuration steps when relevant, and include a screenshot for visible Discord changes when it helps reviewers.

## Dependencies

- Add dependencies with `uv add <package>` (or `uv add --dev <package>` for development-only tools).
- Do not edit `uv.lock` by hand.
- Prefer the standard library or an existing dependency over adding a new one. Mention any new dependency in your summary.

## Configuration and Secrets

Use `bot-config.toml` for settings or set `BOT_CONFIG` to select a different file. Keep tokens and API keys in the local `.env` file and out of commits. Never print or log secrets.

## Boundaries

**Always**

- Read the relevant cog or module and its existing tests before changing it.
- Check for existing code or an already-used library that can be extended before writing new functionality.
- Keep changes minimal and consistent with the surrounding code.
- Update `README.md` or `docs/` when user-facing behaviour or setup changes.

**Ask first**

- Changing database schemas or existing slash command names and signatures.
- Adding or upgrading major dependencies.
- Changing `docker/`, `docker-compose.yml` or deployment behaviour.
- Making bulk edits to files in `data/prompts/`.

**Never**

- Edit or rewrite a migration in `migrations/versions/` that has already been merged; add a new one instead.
- Modify the SQLite databases, logs or binary assets in `data/` and `logs/` directly.
- Commit `.env` files, tokens or API keys.
- Reimplement something the project or one of its existing dependencies already provides.
- Disable lint rules or delete failing tests to make a check pass without a clear, commented reason.
- Merge a feature branch into `dev` unless the user explicitly asks.
