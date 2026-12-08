from argparse import Namespace
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import URL, Engine, create_engine, inspect
from sqlalchemy.exc import OperationalError

from slashbot.database.models import DeclarativeBase


@pytest.fixture
def migration_database(tmp_path: Path) -> tuple[Config, Engine]:
    """Configure the Docker startup command for a temporary SQLite database.

    Parameters
    ----------
    tmp_path : pathlib.Path
        Temporary directory for the test database.

    Returns
    -------
    tuple[alembic.config.Config, sqlalchemy.Engine]
        Alembic settings with the empty-database bootstrap enabled and an engine for the same database.

    """
    database = tmp_path / "slashbot.sqlite.db"
    url = URL.create("sqlite", database=str(database))
    config = Config("alembic.ini", cmd_opts=Namespace(x=["bootstrap_empty=true"]))
    config.set_main_option("sqlalchemy.url", str(url))
    return config, create_engine(url)


@pytest.mark.parametrize("pending_migration", [False, True])
def test_migrate_database_can_start_twice(
    migration_database: tuple[Config, Engine], *, pending_migration: bool
) -> None:
    """Initialize an empty database, apply pending revisions, and restart at head."""
    migration_config, engine = migration_database
    script = ScriptDirectory.from_config(migration_config)
    try:
        command.upgrade(migration_config, "head")
        if pending_migration:
            command.downgrade(migration_config, "-1")

        with engine.begin() as connection:
            connection.exec_driver_sql("INSERT INTO users (discord_id, username) VALUES (123, 'retained')")

        command.upgrade(migration_config, "head")
        command.upgrade(migration_config, "head")
        with engine.connect() as connection:
            assert MigrationContext.configure(connection).get_current_heads() == tuple(script.get_heads())
            assert set(DeclarativeBase.metadata.tables).issubset(inspect(connection).get_table_names())
            assert connection.exec_driver_sql("SELECT username FROM users").scalar_one() == "retained"
    finally:
        engine.dispose()


def test_migrate_database_rejects_unknown_unversioned_schema(migration_database: tuple[Config, Engine]) -> None:
    """Leave an unidentified database unversioned so startup can report a migration error."""
    migration_config, engine = migration_database
    try:
        with engine.begin() as connection:
            connection.exec_driver_sql("CREATE TABLE unrelated (id INTEGER PRIMARY KEY)")

        with pytest.raises(OperationalError, match="no such table"):
            command.upgrade(migration_config, "head")

        assert inspect(engine).get_table_names() == ["unrelated"]
    finally:
        engine.dispose()
