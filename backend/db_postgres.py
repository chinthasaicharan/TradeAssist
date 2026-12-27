"""
Postgres (Neon) layer — ALL app data lives here: users (auth), pinned trades,
Pine strategies and per-user settings (Kotak keys, encrypted). Previously
user content lived in SQLite (database.py); a one-time guarded import copies
any existing SQLite rows into Postgres on first boot after this change.

Enabled only when DATABASE_URL is set. Endpoints degrade to 503 without
it, so the app still runs locally with zero setup.
"""
from __future__ import annotations

import logging
import os
from datetime import datetime, timezone

import psycopg
from psycopg.rows import dict_row

log = logging.getLogger("db_postgres")


def database_url() -> str:
    return os.getenv("DATABASE_URL", "").strip()


def postgres_enabled() -> bool:
    return bool(database_url())


def get_pg() -> psycopg.Connection:
    """
    Fresh connection per call — traffic is tiny, and Neon's pooler
    (PgBouncer in transaction mode) rejects named prepared statements, so
    psycopg's auto-prepare is disabled.
    """
    url = database_url()
    if not url:
        raise RuntimeError("DATABASE_URL not set — Postgres disabled")
    conn = psycopg.connect(url, row_factory=dict_row, sslmode="require", connect_timeout=10)
    conn.prepare_threshold = None   # PgBouncer-safe
    return conn


_ensured = False


def init_postgres() -> bool:
    """Create all tables + run the one-time SQLite import. Idempotent."""
    global _ensured
    if _ensured or not postgres_enabled():
        return _ensured
    with get_pg() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS users (
                id            TEXT PRIMARY KEY,          -- UUID
                email         TEXT UNIQUE NOT NULL,
                username      TEXT UNIQUE NOT NULL,
                password_hash TEXT NOT NULL,
                created_at    TEXT NOT NULL,             -- ISO-8601
                is_active     BOOLEAN NOT NULL DEFAULT TRUE
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS pinned_trades (
                id            TEXT PRIMARY KEY,
                user_id       TEXT NOT NULL,
                ticker        TEXT NOT NULL,
                company_name  TEXT NOT NULL,
                trade_type    TEXT NOT NULL CHECK (trade_type IN ('BTST','Recommendation')),
                verdict       TEXT NOT NULL,
                entry_price   DOUBLE PRECISION NOT NULL,
                target_price  DOUBLE PRECISION NOT NULL,
                stop_loss     DOUBLE PRECISION NOT NULL,
                risk_reward   DOUBLE PRECISION NOT NULL,
                confidence    DOUBLE PRECISION NOT NULL,
                pinned_at     TEXT NOT NULL,             -- ISO-8601
                note          TEXT NOT NULL DEFAULT ''
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS pine_strategies (
                id           TEXT PRIMARY KEY,
                user_id      TEXT NOT NULL,
                name         TEXT NOT NULL,
                description  TEXT NOT NULL DEFAULT '',
                script       TEXT NOT NULL,
                conditions   TEXT NOT NULL DEFAULT '[]', -- JSON array
                is_builtin   BOOLEAN NOT NULL DEFAULT FALSE,
                created_at   TEXT NOT NULL,              -- ISO-8601
                updated_at   TEXT NOT NULL
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS user_settings (
                user_id            TEXT PRIMARY KEY,
                kotak_consumer_key TEXT NOT NULL DEFAULT '', -- encrypted (secret_box)
                kotak_environment  TEXT NOT NULL DEFAULT 'prod',
                updated_at         TEXT NOT NULL
            )
        """)
        conn.commit()
    _import_sqlite_if_needed()
    _import_sqlite_settings_if_needed()
    _ensured = True
    log.info("Postgres tables ready")
    return True


def _import_sqlite_if_needed() -> None:
    """
    One-time copy of existing SQLite rows into Postgres, so upgrading
    deployments (Render disk, local dev) keep their trades and strategies.
    Guarded by a marker row — never re-imports, even if the user later
    deletes everything from Postgres.
    """
    try:
        from database import get_conn   # local import: only needed for the legacy source
    except Exception:
        return

    marker_done_at = datetime.now(timezone.utc).isoformat()

    with get_pg() as pg:
        pg.execute("""
            CREATE TABLE IF NOT EXISTS pg_migration_meta (
                key     TEXT PRIMARY KEY,
                done_at TEXT NOT NULL
            )
        """)
        pg.commit()
        if pg.execute(
            "SELECT 1 FROM pg_migration_meta WHERE key = %s", ("sqlite_import_v1",)
        ).fetchone():
            return

        imported = {"pinned_trades": 0, "pine_strategies": 0}
        try:
            sqlite_conn = get_conn()
            trades = sqlite_conn.execute("SELECT * FROM pinned_trades").fetchall()
            strats = sqlite_conn.execute("SELECT * FROM pine_strategies").fetchall()
        except Exception as e:
            log.warning("SQLite source unavailable for import (%s) — marking done", e)
            pg.execute(
                "INSERT INTO pg_migration_meta (key, done_at) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                ("sqlite_import_v1", marker_done_at),
            )
            pg.commit()
            return

        for r in trades:
            row = dict(r)
            pg.execute("""
                INSERT INTO pinned_trades
                    (id, user_id, ticker, company_name, trade_type, verdict,
                     entry_price, target_price, stop_loss, risk_reward, confidence,
                     pinned_at, note)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                ON CONFLICT (id) DO NOTHING
            """, (row["id"], row["user_id"], row["ticker"], row["company_name"],
                  row["trade_type"], row["verdict"], row["entry_price"],
                  row["target_price"], row["stop_loss"], row["risk_reward"],
                  row["confidence"], row["pinned_at"], row["note"]))
            imported["pinned_trades"] += 1

        for r in strats:
            row = dict(r)
            pg.execute("""
                INSERT INTO pine_strategies
                    (id, user_id, name, description, script, conditions,
                     is_builtin, created_at, updated_at)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)
                ON CONFLICT (id) DO NOTHING
            """, (row["id"], row["user_id"], row["name"], row["description"],
                  row["script"], row["conditions"], bool(row["is_builtin"]),
                  row["created_at"], row["updated_at"]))
            imported["pine_strategies"] += 1

        pg.execute(
            "INSERT INTO pg_migration_meta (key, done_at) VALUES (%s, %s) ON CONFLICT DO NOTHING",
            ("sqlite_import_v1", marker_done_at),
        )
        pg.commit()
        log.info("SQLite → Postgres import done: %s", imported)


def _import_sqlite_settings_if_needed() -> None:
    """One-time copy of per-user settings (Kotak key) from SQLite, encrypted."""
    try:
        import secret_box
        from database import get_conn   # local import: legacy source only
    except Exception:
        return

    done_at = datetime.now(timezone.utc).isoformat()
    with get_pg() as pg:
        pg.execute("""
            CREATE TABLE IF NOT EXISTS pg_migration_meta (
                key     TEXT PRIMARY KEY,
                done_at TEXT NOT NULL
            )
        """)
        pg.commit()
        if pg.execute(
            "SELECT 1 FROM pg_migration_meta WHERE key = %s", ("sqlite_settings_import_v1",)
        ).fetchone():
            return

        count = 0
        try:
            sqlite_conn = get_conn()
            rows = sqlite_conn.execute(
                "SELECT user_id, kotak_consumer_key, kotak_environment, updated_at FROM user_settings"
            ).fetchall()
        except Exception as e:
            log.warning("SQLite user_settings unavailable for import (%s) — skipping", e)
            rows = []

        has_plain_secret = any(
            (dict(r).get("kotak_consumer_key") or "") for r in rows
        )
        if has_plain_secret and not secret_box.has_stable_key():
            # Do not encrypt with an ephemeral key; retry once configured.
            log.warning(
                "SQLite user_settings import deferred — set SETTINGS_ENCRYPTION_KEY or JWT_SECRET"
            )
            return

        for r in rows:
            row = dict(r)
            uid = row.get("user_id") or ""
            if not uid or uid == "anon":
                continue
            raw_key = row.get("kotak_consumer_key") or ""
            enc_key = secret_box.encrypt(secret_box.decrypt(raw_key)) if raw_key else ""
            pg.execute("""
                INSERT INTO user_settings
                    (user_id, kotak_consumer_key, kotak_environment, updated_at)
                VALUES (%s,%s,%s,%s)
                ON CONFLICT (user_id) DO NOTHING
            """, (uid, enc_key, row.get("kotak_environment") or "prod",
                  row.get("updated_at") or done_at))
            count += 1

        pg.execute(
            "INSERT INTO pg_migration_meta (key, done_at) VALUES (%s, %s) ON CONFLICT DO NOTHING",
            ("sqlite_settings_import_v1", done_at),
        )
        pg.commit()
        log.info("SQLite user_settings → Postgres import done: %d rows", count)
