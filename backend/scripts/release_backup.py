"""Create a restricted database backup before release; never print connection credentials."""
import os
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from app.core.config import settings


def main():
    url = make_url(settings.DATABASE_URL.replace("postgresql+asyncpg://", "postgresql+psycopg2://", 1))
    engine = create_engine(url)
    with engine.connect() as connection:
        duplicate = connection.execute(text("SELECT suggested_voucher_id FROM bank_transactions WHERE is_matched = true AND suggested_voucher_id IS NOT NULL GROUP BY suggested_voucher_id HAVING count(*) > 1 LIMIT 1")).first()
        if duplicate:
            raise RuntimeError("Release blocked: a voucher is matched to multiple bank statement lines; review the matches first")
    backup_dir = Path("/release-backups")
    backup_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.umask(0o077)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    destination = backup_dir / f"clearbook-{stamp}-{settings.RELEASE_SHA[:12]}.dump"
    env = os.environ.copy()
    env.update(PGHOST=url.host or "localhost", PGPORT=str(url.port or 5432), PGUSER=url.username or "", PGPASSWORD=url.password or "", PGDATABASE=url.database or "")
    if "sslmode" in url.query:
        env["PGSSLMODE"] = str(url.query["sslmode"])
    result = subprocess.run(["pg_dump", "--format=custom", "--no-owner", "--no-acl", "--file", str(destination)], env=env, capture_output=True)
    if result.returncode:
        raise RuntimeError("Database backup failed; release stopped before migrations")
    check = subprocess.run(["pg_restore", "--list", str(destination)], capture_output=True)
    if check.returncode or destination.stat().st_size == 0:
        raise RuntimeError("Database backup validation failed")
    print(f"Database backup created and archive checked: {destination.name}")


if __name__ == "__main__":
    main()
