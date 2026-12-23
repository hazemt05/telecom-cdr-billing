"""
Database abstraction layer supporting:
- SQLite (default for instant local development & testing)
- PostgreSQL (for Amazon RDS deployment on AWS)

Set DB_BACKEND=postgres in .env when deploying to AWS RDS.
"""

import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

try:
    from dotenv import load_dotenv
except ImportError:
    def load_dotenv(*args, **kwargs):
        return False

BASE_DIR = Path(__file__).resolve().parents[1]
load_dotenv(BASE_DIR / ".env")

DB_BACKEND = os.getenv("DB_BACKEND", "sqlite").lower()
SQLITE_PATH = BASE_DIR / "data" / "telecom_billing.db"


class DBConnection:
    """Thin wrapper normalizing placeholder syntax (%s vs ?) and dict rows."""

    def __init__(self, conn: Any, backend: str):
        self._conn = conn
        self.backend = backend

    def _adapt_sql(self, sql: str) -> str:
        if self.backend == "sqlite":
            return sql.replace("%s", "?")
        return sql

    def execute(self, sql: str, params: tuple = ()) -> Any:
        cur = self._conn.cursor()
        adapted = self._adapt_sql(sql)
        if params:
            cur.execute(adapted, params)
        else:
            cur.execute(adapted)
        return cur

    def fetchall(self, sql: str, params: tuple = ()) -> list[dict]:
        cur = self.execute(sql, params)
        cols = [d[0] for d in cur.description]
        return [dict(zip(cols, row)) for row in cur.fetchall()]

    def fetchone(self, sql: str, params: tuple = ()) -> dict | None:
        cur = self.execute(sql, params)
        row = cur.fetchone()
        if row is None:
            return None
        cols = [d[0] for d in cur.description]
        return dict(zip(cols, row))

    def commit(self) -> None:
        self._conn.commit()

    def rollback(self) -> None:
        self._conn.rollback()

    def close(self) -> None:
        self._conn.close()


@contextmanager
def get_db() -> Iterator[DBConnection]:
    if DB_BACKEND == "postgres":
        import psycopg2

        conn = psycopg2.connect(
            host=os.getenv("DB_HOST", "localhost"),
            port=int(os.getenv("DB_PORT", "5432")),
            dbname=os.getenv("DB_NAME", "telecom_billing"),
            user=os.getenv("DB_USER", "postgres"),
            password=os.getenv("DB_PASSWORD", ""),
        )
        db = DBConnection(conn, "postgres")
    else:
        SQLITE_PATH.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(SQLITE_PATH)
        conn.execute("PRAGMA foreign_keys = ON;")
        db = DBConnection(conn, "sqlite")

    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


SQLITE_SCHEMA = """
CREATE TABLE IF NOT EXISTS tariff_plans (
    plan_id             INTEGER PRIMARY KEY AUTOINCREMENT,
    plan_name           TEXT NOT NULL UNIQUE,
    monthly_fee         REAL NOT NULL DEFAULT 0.0,
    voice_rate_per_min  REAL NOT NULL,
    sms_rate_per_msg    REAL NOT NULL,
    data_rate_per_mb    REAL NOT NULL,
    roaming_multiplier  REAL NOT NULL DEFAULT 3.0,
    included_voice_mins INTEGER NOT NULL DEFAULT 0,
    included_sms_count  INTEGER NOT NULL DEFAULT 0,
    included_data_mb    REAL NOT NULL DEFAULT 0.0,
    created_at          TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS subscribers (
    subscriber_id       INTEGER PRIMARY KEY AUTOINCREMENT,
    msisdn              TEXT NOT NULL UNIQUE,
    full_name           TEXT NOT NULL,
    home_country        TEXT NOT NULL DEFAULT 'EGY',
    plan_id             INTEGER NOT NULL REFERENCES tariff_plans(plan_id),
    rem_voice_mins      INTEGER NOT NULL DEFAULT 0,
    rem_sms_count       INTEGER NOT NULL DEFAULT 0,
    rem_data_mb         REAL NOT NULL DEFAULT 0.0,
    status              TEXT NOT NULL DEFAULT 'ACTIVE',
    created_at          TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS cdr_batches (
    batch_id            TEXT PRIMARY KEY,
    msc_node            TEXT NOT NULL,
    source_file         TEXT NOT NULL,
    s3_archive_uri      TEXT,
    total_records       INTEGER NOT NULL DEFAULT 0,
    valid_records       INTEGER NOT NULL DEFAULT 0,
    duplicate_records   INTEGER NOT NULL DEFAULT 0,
    malformed_records   INTEGER NOT NULL DEFAULT 0,
    ingested_at         TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS rated_cdrs (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    cdr_id              TEXT NOT NULL UNIQUE,
    batch_id            TEXT NOT NULL REFERENCES cdr_batches(batch_id),
    subscriber_id       INTEGER NOT NULL REFERENCES subscribers(subscriber_id),
    caller_msisdn       TEXT NOT NULL,
    callee_msisdn       TEXT,
    service_type        TEXT NOT NULL CHECK (service_type IN ('VOICE', 'SMS', 'DATA_5G')),
    event_timestamp     TEXT NOT NULL,
    duration_sec        INTEGER NOT NULL DEFAULT 0,
    data_volume_mb      REAL NOT NULL DEFAULT 0.0,
    origin_country      TEXT NOT NULL DEFAULT 'EGY',
    is_roaming          INTEGER NOT NULL DEFAULT 0,
    bundle_deducted     REAL NOT NULL DEFAULT 0.0,
    rated_amount        REAL NOT NULL DEFAULT 0.0,
    rated_at            TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_rated_cdrs_sub_time ON rated_cdrs (subscriber_id, event_timestamp);
CREATE INDEX IF NOT EXISTS idx_rated_cdrs_caller_time ON rated_cdrs (caller_msisdn, event_timestamp);
CREATE INDEX IF NOT EXISTS idx_rated_cdrs_batch ON rated_cdrs (batch_id);

CREATE TABLE IF NOT EXISTS invoices (
    invoice_id          INTEGER PRIMARY KEY AUTOINCREMENT,
    subscriber_id       INTEGER NOT NULL REFERENCES subscribers(subscriber_id),
    billing_month       TEXT NOT NULL,
    monthly_fee         REAL NOT NULL DEFAULT 0.0,
    voice_charges       REAL NOT NULL DEFAULT 0.0,
    sms_charges         REAL NOT NULL DEFAULT 0.0,
    data_charges        REAL NOT NULL DEFAULT 0.0,
    roaming_charges     REAL NOT NULL DEFAULT 0.0,
    total_amount        REAL NOT NULL DEFAULT 0.0,
    cdr_count           INTEGER NOT NULL DEFAULT 0,
    status              TEXT NOT NULL DEFAULT 'GENERATED',
    generated_at        TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (subscriber_id, billing_month)
);

CREATE TABLE IF NOT EXISTS lawful_intercept_audit_logs (
    audit_id            INTEGER PRIMARY KEY AUTOINCREMENT,
    actor_role          TEXT NOT NULL,
    target_msisdn       TEXT NOT NULL,
    warrant_id          TEXT,
    action              TEXT NOT NULL,
    client_ip           TEXT,
    records_returned    INTEGER NOT NULL DEFAULT 0,
    accessed_at         TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
"""


def init_db() -> None:
    """Create tables and seed tariff plans + 20 sample subscribers if empty."""
    with get_db() as db:
        if db.backend == "postgres":
            schema_sql = (BASE_DIR / "db" / "schema.sql").read_text(encoding="utf-8")
            seed_sql = (BASE_DIR / "db" / "seed.sql").read_text(encoding="utf-8")
            db.execute(schema_sql)
            db.execute(seed_sql)
            return

        db._conn.executescript(SQLITE_SCHEMA)

        existing = db.fetchone("SELECT COUNT(*) AS cnt FROM tariff_plans")
        if existing and existing["cnt"] == 0:
            plans = [
                ("Basic Prepaid", 5.00, 0.0800, 0.0200, 0.0150, 3.50, 100, 50, 2048.00),
                ("5G Pro Postpaid", 25.00, 0.0500, 0.0100, 0.0080, 2.50, 500, 200, 20480.00),
                ("Enterprise Roamer", 60.00, 0.0300, 0.0050, 0.0050, 1.50, 2000, 500, 51200.00),
            ]
            for p in plans:
                db.execute(
                    """
                    INSERT INTO tariff_plans (
                        plan_name, monthly_fee, voice_rate_per_min, sms_rate_per_msg,
                        data_rate_per_mb, roaming_multiplier, included_voice_mins,
                        included_sms_count, included_data_mb
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    p,
                )

        existing_subs = db.fetchone("SELECT COUNT(*) AS cnt FROM subscribers")
        if existing_subs and existing_subs["cnt"] == 0:
            plan_bundles = {
                1: (100, 50, 2048.00),
                2: (500, 200, 20480.00),
                3: (2000, 500, 51200.00),
            }
            for i in range(1, 21):
                plan_id = ((i - 1) % 3) + 1
                v, s, d = plan_bundles[plan_id]
                db.execute(
                    """
                    INSERT INTO subscribers (
                        msisdn, full_name, home_country, plan_id,
                        rem_voice_mins, rem_sms_count, rem_data_mb
                    ) VALUES (%s, %s, 'EGY', %s, %s, %s, %s)
                    """,
                    (f"+20100000{i:04d}", f"Subscriber {i}", plan_id, v, s, d),
                )
