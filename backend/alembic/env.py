"""Alembic environment: reads URL from app settings, imports all models."""
from logging.config import fileConfig
from alembic import context
from sqlalchemy import engine_from_config, pool
from app.core.settings import Settings
from app.db import Base
from app.models import *  # noqa: F401,F403 - register all models on Base.metadata
config = context.config
# `fileConfig` disables every existing logger by default; the migration test
# harness runs this env.py in-process inside pytest, where that would silence
# the app's loggers for the rest of the session (alembic's own template: the
# caller opts out with attributes["configure_logger"] = False).
if config.config_file_name is not None and config.attributes.get("configure_logger", True):
    fileConfig(config.config_file_name)
settings = Settings()
config.set_main_option("sqlalchemy.url", settings.db_url_sync())
target_metadata = Base.metadata
def run_migrations_offline() -> None:
    context.configure(
        url=settings.db_url_sync(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()
def run_migrations_online() -> None:
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    with connectable.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata)
        with context.begin_transaction():
            context.run_migrations()
if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
