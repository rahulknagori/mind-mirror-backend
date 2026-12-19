from logging.config import fileConfig

from sqlalchemy import engine_from_config
from sqlalchemy import pool

from alembic import context

# Import your app's configuration
import sys
from pathlib import Path

# Add the app directory to the path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.config import settings
from app.core.database import Base
# Import all models so Alembic can detect them for autogenerate
from app.models import User, Medicine, Supplier, Customer, Bill, BillItem, Purchase, PurchaseItem

# this is the Alembic Config object, which provides
# access to the values within the .ini file in use.
config = context.config

# Interpret the config file for Python logging.
# This line sets up loggers basically.
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

# Set the database URL from your settings
database_url = settings.DATABASE_URL

# Handle different environments:
# 1. If running Alembic locally (not in Docker), use localhost
# 2. If running Alembic in Docker, use host.docker.internal to reach host database
# 3. If DATABASE_URL uses 'db' hostname but we're running locally, switch to localhost

import os
is_running_in_docker = os.path.exists('/.dockerenv')

if database_url:
    if "@db:" in database_url and not is_running_in_docker:
        # Running Alembic locally but DATABASE_URL points to Docker hostname
        # Replace db:5432 with localhost:5433 for local development
        database_url = database_url.replace("@db:5432", "@localhost:5433")
        print(f"⚠️  Detected Docker hostname 'db' - switching to localhost:5433 for local development")
    elif "@host.docker.internal:" in database_url and not is_running_in_docker:
        # Running Alembic locally, replace host.docker.internal with localhost
        database_url = database_url.replace("@host.docker.internal:", "@localhost:")
        print(f"ℹ️  Running locally - using localhost instead of host.docker.internal")

from app.core.db_url import sync_db_url

# Normalise for psycopg2 (driver name + sslmode); escape % for configparser
sync_url = sync_db_url(database_url).render_as_string(hide_password=False)
config.set_main_option("sqlalchemy.url", sync_url.replace("%", "%%"))

# add your model's MetaData object here
# for 'autogenerate' support
target_metadata = Base.metadata

# other values from the config, defined by the needs of env.py,
# can be acquired:
# my_important_option = config.get_main_option("my_important_option")
# ... etc.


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

    with connectable.connect() as connection:
        context.configure(
            connection=connection, target_metadata=target_metadata
        )

        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
