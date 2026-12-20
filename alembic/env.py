"""Alembic environment — builds the schema from persistence models metadata."""

from logging.config import fileConfig

from alembic import context
from sqlalchemy import engine_from_config, pool

from app.core.config import get_settings
from app.infrastructure.persistence.base import Base
import app.infrastructure.persistence.models  # noqa: F401 — register all models on metadata

# Tables not managed by this app's metadata (ignore during autogenerate).
EXCLUDE_TABLES = {
    "jobs",
    "job_batches",
    "failed_jobs",
    "cache",
    "cache_locks",
    "sessions",
    "migrations",
}

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata
settings = get_settings()
sync_url = settings.database_url.replace("+aiomysql", "+pymysql")
config.set_main_option("sqlalchemy.url", sync_url)


def include_object(object_, name, type_, reflected, compare_to):
    if type_ == "table" and name in EXCLUDE_TABLES:
        return False
    return True


def _ensure_utf8mb4_default(connection) -> None:
    """Make new tables utf8mb4 even when the server default is latin1.

    Shared hosts (e.g. cPanel MySQL) often default to latin1, which silently
    turns Vietnamese text into "?". Tables created by migrations inherit the
    database default, so set it before any CREATE TABLE runs.
    """
    if connection.dialect.name != "mysql":
        return
    db = connection.exec_driver_sql("SELECT DATABASE()").scalar()
    charset = connection.exec_driver_sql(
        "SELECT default_character_set_name FROM information_schema.schemata "
        "WHERE schema_name = DATABASE()"
    ).scalar()
    if db and charset != "utf8mb4":
        connection.exec_driver_sql(
            f"ALTER DATABASE `{db}` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci"
        )
    # Always end the autobegun transaction: otherwise alembic's
    # begin_transaction() joins it and never commits, so data UPDATEs and the
    # alembic_version stamp were silently rolled back (only DDL, which MySQL
    # auto-commits, survived).
    connection.commit()


def run_migrations_offline() -> None:
    url = config.get_main_option("sqlalchemy.url")
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        include_object=include_object,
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
        _ensure_utf8mb4_default(connection)
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            include_object=include_object,
        )
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
