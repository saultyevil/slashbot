# ruff: noqa: INP001
"""Configure Alembic for Slashbot's database schema."""

from logging.config import fileConfig

from alembic import context
from sqlalchemy import engine_from_config, inspect, pool

from slashbot.database.models import DeclarativeBase

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = DeclarativeBase.metadata


def run_migrations_offline() -> None:
    """Run migrations in 'offline' mode.

    This configures the context with just a URL
    and not an Engine, though an Engine is acceptable
    here as well.  By skipping the Engine creation
    we don't even need a DBAPI to be available.

    Calls to context.execute() here emit the given string to the
    script output.

    """
    url = config.get_main_option("sqlalchemy.url")
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Run migrations in 'online' mode.

    In this scenario we need to create an Engine
    and associate a connection with the context.

    """
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )

    bootstrap_empty = context.get_x_argument(as_dictionary=True).get("bootstrap_empty") == "true"
    with connectable.begin() as connection:
        if bootstrap_empty:
            # Keep the empty-database check, schema creation, and stamp in one SQLite transaction.
            connection.exec_driver_sql("BEGIN IMMEDIATE")
        context.configure(connection=connection, target_metadata=target_metadata)
        with context.begin_transaction():
            migration = context.get_context()
            if (
                bootstrap_empty
                and not migration.get_current_heads()
                and not (set(inspect(connection).get_table_names()) - {"alembic_version"})
            ):
                # The earliest migration assumes that the original schema already exists.
                target_metadata.create_all(connection)
                migration.stamp(context.script, "head")
            else:
                context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
