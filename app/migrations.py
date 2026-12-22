"""Small in-place schema upgrades for databases created by an earlier version.

`create_all` only creates missing tables; columns added later are added here.
Safe to run at every start: each change is tried on its own, and a change the database
user may not make (a table owned by another website's user) is logged and skipped.

Run once with the database administrator after an upgrade, so nothing is skipped:
    MIGRATE_DATABASE_URL=postgresql://<admin>:<password>@db:5432/<db> python -m app.migrations
"""
import logging

from sqlalchemy import inspect, text
from sqlalchemy.engine import Engine

log = logging.getLogger("voltcare.migrations")

SITE_TABLES = ("leads", "orders", "diagnostic_requests", "contact_requests", "call_sessions", "documents",
               "appointments", "mail_messages")


def _run(engine: Engine, sql: str) -> None:
    try:
        with engine.begin() as conn:
            conn.execute(text(sql))
    except Exception as e:  # noqa: BLE001 - one failed change must not stop the others
        log.warning("Migration ignorée (%s) : %s", sql.split(" ADD ")[0][:60], str(e).splitlines()[0][:160])


def _default_sql(col) -> str:
    """SQL default for a column added to a table that already has rows."""
    d = col.default.arg if col.default is not None and not callable(col.default.arg) else None
    if col.server_default is not None:
        d = col.server_default.arg if isinstance(col.server_default.arg, str) else d
    if isinstance(d, bool):
        return " DEFAULT TRUE" if d else " DEFAULT FALSE"
    if isinstance(d, (int, float)):
        return f" DEFAULT {d}"
    if isinstance(d, str):
        return " DEFAULT '" + d.replace("'", "''") + "'"
    return ""


def add_missing_columns(engine: Engine) -> None:
    """Every column of the models that the existing tables don't have yet (added as nullable)."""
    from app.database import Base

    insp = inspect(engine)
    existing_tables = set(insp.get_table_names())
    for table in Base.metadata.sorted_tables:
        if table.name not in existing_tables:
            continue
        have = {c["name"] for c in insp.get_columns(table.name)}
        for col in table.columns:
            if col.name in have:
                continue
            col_type = col.type.compile(dialect=engine.dialect)
            _run(engine, f'ALTER TABLE {table.name} ADD COLUMN IF NOT EXISTS "{col.name}" {col_type}{_default_sql(col)}')


def upgrade(engine: Engine) -> None:
    insp = inspect(engine)
    tables = set(insp.get_table_names())
    for t, default in [(t, "voltcare") for t in SITE_TABLES] + [("expenses", "")]:  # expenses: "" = every website
        if t not in tables:
            continue
        if "site" not in {c["name"] for c in insp.get_columns(t)}:
            _run(engine, f"ALTER TABLE {t} ADD COLUMN IF NOT EXISTS site VARCHAR(30) NOT NULL DEFAULT '{default}'")
        if f"ix_{t}_site" not in {i["name"] for i in insp.get_indexes(t)}:
            _run(engine, f"CREATE INDEX IF NOT EXISTS ix_{t}_site ON {t} (site)")
    add_missing_columns(engine)
    # appointments and emails belong to the website of their client
    for t in ("appointments", "mail_messages"):
        _run(engine, f"UPDATE {t} x SET site = l.site FROM leads l WHERE x.lead_id = l.id AND x.site <> l.site")


if __name__ == "__main__":
    import os

    from sqlalchemy import create_engine

    from app.database import Base, engine as app_engine
    import app.models  # noqa: F401 - registers the tables

    logging.basicConfig(level=logging.INFO)
    url = os.environ.get("MIGRATE_DATABASE_URL")
    eng = create_engine(url) if url else app_engine
    Base.metadata.create_all(bind=eng)
    upgrade(eng)
    print("migrations OK")
