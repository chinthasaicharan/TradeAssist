"""
Lightweight SQLite database layer using Python's built-in sqlite3.
No ORM, no new dependencies beyond stdlib.

DB path priority:
  1. DATABASE_PATH env var (set this in Render to /var/data/tradeassist.db)
  2. /var/data/tradeassist.db  (Render persistent disk mount point)
  3. <backend_dir>/tradeassist.db  (local dev fallback)
"""
import os
import sqlite3
from pathlib import Path

def _resolve_db_path() -> Path:
    # Explicit override via env var
    env = os.getenv("DATABASE_PATH", "").strip()
    if env:
        p = Path(env)
        p.parent.mkdir(parents=True, exist_ok=True)
        return p
    # Render persistent disk convention
    render_path = Path("/var/data/tradeassist.db")
    if render_path.parent.exists():
        return render_path
    # Local dev fallback
    return Path(__file__).parent / "tradeassist.db"

DB_PATH = _resolve_db_path()


def get_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(str(DB_PATH), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    # NOTE: foreign_keys intentionally OFF — user ids now come from Postgres
    # (Neon) and cannot satisfy SQLite REFERENCES users(id) constraints.
    return conn


def init_db() -> None:
    """Create/migrate tables. Safe to call repeatedly (all IF NOT EXISTS)."""
    with get_conn() as conn:
        # ── Users ─────────────────────────────────────────────────────────
        conn.execute("""
            CREATE TABLE IF NOT EXISTS users (
                id           TEXT PRIMARY KEY,          -- UUID
                email        TEXT UNIQUE NOT NULL,
                username     TEXT UNIQUE NOT NULL,
                password_hash TEXT NOT NULL,
                created_at   TEXT NOT NULL,             -- ISO-8601
                is_active    INTEGER NOT NULL DEFAULT 1
            )
        """)

        # ── Pinned trades (user-scoped; ids come from Postgres auth) ───────
        conn.execute("""
            CREATE TABLE IF NOT EXISTS pinned_trades (
                id            TEXT PRIMARY KEY,
                user_id       TEXT NOT NULL,
                ticker        TEXT NOT NULL,
                company_name  TEXT NOT NULL,
                trade_type    TEXT NOT NULL CHECK (trade_type IN ('BTST','Recommendation')),
                verdict       TEXT NOT NULL,
                entry_price   REAL NOT NULL,
                target_price  REAL NOT NULL,
                stop_loss     REAL NOT NULL,
                risk_reward   REAL NOT NULL,
                confidence    REAL NOT NULL,
                pinned_at     TEXT NOT NULL,
                note          TEXT NOT NULL DEFAULT ''
            )
        """)

        # Add user_id to existing table if migrating from old schema
        try:
            conn.execute("ALTER TABLE pinned_trades ADD COLUMN user_id TEXT NOT NULL DEFAULT 'legacy'")
        except Exception:
            pass  # column already exists

        # ── Pine Script Strategies (user-scoped; ids come from Postgres auth) ─
        conn.execute("""
            CREATE TABLE IF NOT EXISTS pine_strategies (
                id           TEXT PRIMARY KEY,
                user_id      TEXT NOT NULL,
                name         TEXT NOT NULL,
                description  TEXT NOT NULL DEFAULT '',
                script       TEXT NOT NULL,
                is_builtin   INTEGER NOT NULL DEFAULT 0,
                created_at   TEXT NOT NULL,
                updated_at   TEXT NOT NULL
            )
        """)

        # Rule-based strategy conditions (JSON array) — custom strategy builder
        try:
            conn.execute("ALTER TABLE pine_strategies ADD COLUMN conditions TEXT NOT NULL DEFAULT '[]'")
        except Exception:
            pass  # column already exists

        # ── Per-user account settings (broker API keys etc.) ─────────────────
        # user_id comes from Postgres auth; 'anon' rows are never created —
        # saving settings requires login.
        conn.execute("""
            CREATE TABLE IF NOT EXISTS user_settings (
                user_id            TEXT PRIMARY KEY,
                kotak_consumer_key TEXT NOT NULL DEFAULT '',
                kotak_environment  TEXT NOT NULL DEFAULT 'prod',
                updated_at         TEXT NOT NULL
            )
        """)

        conn.commit()

        # Encrypt any legacy plaintext broker keys stored by older builds.
        try:
            import secret_box
            rows = conn.execute(
                "SELECT user_id, kotak_consumer_key FROM user_settings"
            ).fetchall()
            plain = [r for r in rows if (r["kotak_consumer_key"] or "")
                     and not secret_box.is_encrypted(r["kotak_consumer_key"])]
            if plain:
                if secret_box.has_stable_key():
                    for r in plain:
                        conn.execute(
                            "UPDATE user_settings SET kotak_consumer_key=? WHERE user_id=?",
                            (secret_box.encrypt(r["kotak_consumer_key"]), r["user_id"]),
                        )
                    conn.commit()
                else:
                    import logging
                    logging.getLogger("database").warning(
                        "Legacy user_settings keys remain plaintext — set "
                        "SETTINGS_ENCRYPTION_KEY or JWT_SECRET to encrypt them"
                    )
        except Exception as e:
            import logging
            logging.getLogger("database").warning(
                "user_settings encryption migration skipped: %s", e
            )
