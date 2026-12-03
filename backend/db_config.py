"""Environment-only database configuration for maintenance scripts."""
import os


def get_database_url() -> str:
    url = os.environ.get("DATABASE_URL", "").strip()
    if not url:
        raise RuntimeError("Set DATABASE_URL in the environment before running this script.")
    return url


def get_asyncpg_dsn() -> str:
    url = get_database_url()
    if url.startswith("postgresql+asyncpg://"):
        return "postgresql://" + url.removeprefix("postgresql+asyncpg://")
    return url
