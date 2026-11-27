"""SQLite persistence. Tokens stay in the local data directory."""
from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

TEHRAN = ZoneInfo("Asia/Tehran")

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS accounts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    phone TEXT NOT NULL UNIQUE,
    token TEXT NOT NULL,
    proxy TEXT,
    status TEXT NOT NULL DEFAULT 'active',
    daily_cap INTEGER NOT NULL DEFAULT 50,
    views_today INTEGER NOT NULL DEFAULT 0,
    views_day TEXT,
    delay_min REAL NOT NULL DEFAULT 20,
    delay_max REAL NOT NULL DEFAULT 40,
    last_error TEXT,
    last_used_at TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS browser_accounts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    label TEXT NOT NULL,
    phone TEXT,
    status TEXT NOT NULL DEFAULT 'needs_login',
    daily_cap INTEGER NOT NULL DEFAULT 80,
    views_today INTEGER NOT NULL DEFAULT 0,
    views_day TEXT,
    delay_min REAL NOT NULL DEFAULT 25,
    delay_max REAL NOT NULL DEFAULT 45,
    captcha_cooldown_until TEXT,
    captcha_hits_today INTEGER NOT NULL DEFAULT 0,
    captcha_hits_day TEXT,
    proxy_url TEXT,
    fingerprint_json TEXT,
    last_error TEXT,
    last_used_at TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS egress_groups (
    egress_group TEXT PRIMARY KEY,
    views_today INTEGER NOT NULL DEFAULT 0,
    views_day TEXT,
    captcha_cooldown_until TEXT,
    last_error TEXT
);
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    category TEXT NOT NULL,
    keywords TEXT NOT NULL DEFAULT '[]',
    city_id TEXT NOT NULL,
    city_name TEXT NOT NULL,
    title_filter TEXT NOT NULL DEFAULT '[]',
    desc_filter TEXT NOT NULL DEFAULT '[]',
    max_pages INTEGER NOT NULL DEFAULT 0,
    fetch_details INTEGER NOT NULL DEFAULT 1,
    fetch_phones INTEGER NOT NULL DEFAULT 0,
    loop INTEGER NOT NULL DEFAULT 0,
    source_url TEXT,
    status TEXT NOT NULL DEFAULT 'paused',
    query_index INTEGER NOT NULL DEFAULT 0,
    page INTEGER NOT NULL DEFAULT 0,
    pagination_json TEXT,
    query_done INTEGER NOT NULL DEFAULT 0,
    error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS listings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id INTEGER NOT NULL,
    token TEXT NOT NULL,
    title TEXT,
    district TEXT,
    price_text TEXT,
    snippet TEXT,
    description TEXT,
    phone TEXT,
    phone_status TEXT NOT NULL DEFAULT 'none',
    contact_uuid TEXT,
    link TEXT,
    red_text TEXT,
    found_by TEXT,
    specs_json TEXT,
    breadcrumb TEXT,
    created_at TEXT NOT NULL,
    UNIQUE(job_id, token)
);
CREATE TABLE IF NOT EXISTS logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id INTEGER,
    level TEXT NOT NULL,
    message TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS reveal_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL DEFAULT 'reveal',
    account_id INTEGER NOT NULL,
    job_id INTEGER,
    token TEXT,
    seconds_since_prev REAL,
    egress_group TEXT,
    created_at TEXT NOT NULL
);
"""

DEFAULTS = {
    "anon_rps": "1",
    "default_daily_cap": "80",
    "delay_min": "25",
    "delay_max": "45",
    "phone_batch_size": "4",
    "phone_batch_pause_sec": "600",
    "reveals_per_10_min": "5",
    "reveals_per_hour": "20",
    "captcha_cooldown_sec": "2700",
    "egress_daily_cap": "50",
    "egress_captcha_cooldown_sec": "5400",
}


def now_iso() -> str:
    return datetime.now(TEHRAN).isoformat(timespec="seconds")


def today_key() -> str:
    return datetime.now(TEHRAN).date().isoformat()


class Database:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.executescript(SCHEMA)
        self._migrate()
        for key, value in DEFAULTS.items():
            self._conn.execute(
                "INSERT OR IGNORE INTO settings(key, value) VALUES (?, ?)", (key, value)
            )
        self._conn.commit()

    def _migrate(self) -> None:
        cols = {row[1] for row in self._conn.execute("PRAGMA table_info(jobs)").fetchall()}
        if "loop" not in cols:
            self._conn.execute("ALTER TABLE jobs ADD COLUMN loop INTEGER NOT NULL DEFAULT 0")
        if "source_url" not in cols:
            self._conn.execute("ALTER TABLE jobs ADD COLUMN source_url TEXT")
        browser_cols = {
            row[1] for row in self._conn.execute("PRAGMA table_info(browser_accounts)").fetchall()
        }
        if "captcha_cooldown_until" not in browser_cols:
            self._conn.execute("ALTER TABLE browser_accounts ADD COLUMN captcha_cooldown_until TEXT")
        if "captcha_hits_today" not in browser_cols:
            self._conn.execute(
                "ALTER TABLE browser_accounts ADD COLUMN captcha_hits_today INTEGER NOT NULL DEFAULT 0"
            )
        if "captcha_hits_day" not in browser_cols:
            self._conn.execute("ALTER TABLE browser_accounts ADD COLUMN captcha_hits_day TEXT")
        if "proxy_url" not in browser_cols:
            self._conn.execute("ALTER TABLE browser_accounts ADD COLUMN proxy_url TEXT")
        if "fingerprint_json" not in browser_cols:
            self._conn.execute("ALTER TABLE browser_accounts ADD COLUMN fingerprint_json TEXT")
        reveal_cols = {
            row[1] for row in self._conn.execute("PRAGMA table_info(reveal_events)").fetchall()
        }
        if "egress_group" not in reveal_cols:
            self._conn.execute("ALTER TABLE reveal_events ADD COLUMN egress_group TEXT")
        self._migrate_legacy_rate_values()

    def _migrate_legacy_rate_values(self) -> None:
        """Raise unsafe delays/caps from older panel defaults (e.g. 1–5s, cap 500)."""
        from app.rate_policy import (
            DEFAULT_DAILY_CAP,
            DEFAULT_DELAY_MAX,
            DEFAULT_DELAY_MIN,
            MIN_PHONE_DELAY_SEC,
            clamp_daily_cap,
        )

        with self._lock:
            self._conn.execute(
                """UPDATE browser_accounts
                   SET delay_min=?, delay_max=?
                   WHERE delay_min < ? OR delay_max < ?""",
                (DEFAULT_DELAY_MIN, DEFAULT_DELAY_MAX, MIN_PHONE_DELAY_SEC, MIN_PHONE_DELAY_SEC),
            )
            self._conn.execute(
                """UPDATE accounts
                   SET delay_min=?, delay_max=?
                   WHERE delay_min < ? OR delay_max < ?""",
                (DEFAULT_DELAY_MIN, DEFAULT_DELAY_MAX, MIN_PHONE_DELAY_SEC, MIN_PHONE_DELAY_SEC),
            )
            self._conn.execute(
                "UPDATE browser_accounts SET daily_cap=? WHERE daily_cap < 1",
                (clamp_daily_cap(DEFAULT_DAILY_CAP),),
            )
            rows = self._conn.execute("SELECT key, value FROM settings").fetchall()
            for row in rows:
                key = row["key"]
                val = row["value"]
                if key == "default_daily_cap":
                    cap = clamp_daily_cap(int(float(val or 80)))
                    if str(cap) != str(val):
                        self._conn.execute(
                            "UPDATE settings SET value=? WHERE key=?",
                            (str(cap), key),
                        )
                elif key in {"delay_min", "delay_max"}:
                    num = float(val or 0)
                    if num < MIN_PHONE_DELAY_SEC:
                        new_val = str(DEFAULT_DELAY_MIN if key == "delay_min" else DEFAULT_DELAY_MAX)
                        self._conn.execute(
                            "UPDATE settings SET value=? WHERE key=?",
                            (new_val, key),
                        )
                elif key == "phone_batch_pause_sec" and float(val or 0) < 600:
                    self._conn.execute(
                        "UPDATE settings SET value=? WHERE key=?",
                        ("600", key),
                    )
            self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    def setting(self, key: str) -> str:
        with self._lock:
            row = self._conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
            return row["value"] if row else DEFAULTS.get(key, "")

    def settings(self) -> dict[str, str]:
        with self._lock:
            rows = self._conn.execute("SELECT key, value FROM settings").fetchall()
            return {row["key"]: row["value"] for row in rows}

    def update_settings(self, values: dict[str, str]) -> dict[str, str]:
        with self._lock:
            for key, value in values.items():
                if key in DEFAULTS:
                    self._conn.execute(
                        "INSERT INTO settings(key, value) VALUES (?, ?) "
                        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                        (key, str(value)),
                    )
            self._conn.commit()
        return self.settings()

    def add_log(self, job_id: int | None, level: str, message: str) -> dict[str, Any]:
        stamp = now_iso()
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO logs(job_id, level, message, created_at) VALUES (?, ?, ?, ?)",
                (job_id, level, message, stamp),
            )
            self._conn.commit()
            return {"id": cur.lastrowid, "job_id": job_id, "level": level, "message": message, "created_at": stamp}

    def recent_logs(self, limit: int = 200, job_id: int | None = None) -> list[dict[str, Any]]:
        with self._lock:
            if job_id is None:
                rows = self._conn.execute(
                    "SELECT * FROM logs ORDER BY id DESC LIMIT ?", (limit,)
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM logs WHERE job_id=? ORDER BY id DESC LIMIT ?",
                    (job_id, limit),
                ).fetchall()
        return [dict(row) for row in reversed(rows)]

    def create_job(self, fields: dict[str, Any]) -> dict[str, Any]:
        stamp = now_iso()
        with self._lock:
            cur = self._conn.execute(
                """INSERT INTO jobs(
                    name, category, keywords, city_id, city_name, title_filter, desc_filter,
                    max_pages, fetch_details, fetch_phones, loop, source_url, status, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'paused', ?, ?)""",
                (
                    fields["name"],
                    fields["category"],
                    json.dumps(fields["keywords"], ensure_ascii=False),
                    str(fields["city_id"]),
                    fields["city_name"],
                    json.dumps(fields["title_filter"], ensure_ascii=False),
                    json.dumps(fields["desc_filter"], ensure_ascii=False),
                    int(fields["max_pages"]),
                    1 if fields["fetch_details"] else 0,
                    1 if fields["fetch_phones"] else 0,
                    1 if fields.get("loop") else 0,
                    (fields.get("source_url") or None),
                    stamp,
                    stamp,
                ),
            )
            self._conn.commit()
            job_id = cur.lastrowid
        return self.get_job(job_id)

    def get_job(self, job_id: int) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        return _job(row) if row else None

    def list_jobs(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM jobs ORDER BY id DESC").fetchall()
        return [_job(row) for row in rows]

    def update_job(self, job_id: int, **fields: Any) -> None:
        if not fields:
            return
        fields["updated_at"] = now_iso()
        if "pagination" in fields:
            fields["pagination_json"] = json.dumps(fields.pop("pagination"), ensure_ascii=False)
        if "loop" in fields:
            fields["loop"] = 1 if fields["loop"] else 0
        if "fetch_details" in fields:
            fields["fetch_details"] = 1 if fields["fetch_details"] else 0
        if "fetch_phones" in fields:
            fields["fetch_phones"] = 1 if fields["fetch_phones"] else 0
        cols = ", ".join(f"{key}=?" for key in fields)
        with self._lock:
            self._conn.execute(
                f"UPDATE jobs SET {cols} WHERE id=?", (*fields.values(), job_id)
            )
            self._conn.commit()

    def set_status(self, job_id: int, status: str, error: str | None = None) -> None:
        self.update_job(job_id, status=status, error=error)

    def jobs_to_resume(self) -> list[int]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT id FROM jobs WHERE status='running'"
            ).fetchall()
        return [row["id"] for row in rows]

    def upsert_listing(self, job_id: int, record: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        stamp = now_iso()
        with self._lock:
            existing = self._conn.execute(
                "SELECT * FROM listings WHERE job_id=? AND token=?",
                (job_id, record["token"]),
            ).fetchone()
            if existing:
                return dict(existing), False
            self._conn.execute(
                """INSERT INTO listings(
                    job_id, token, title, district, price_text, snippet, description, phone,
                    phone_status, contact_uuid, link, red_text, found_by, specs_json, breadcrumb, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    job_id,
                    record["token"],
                    record.get("title"),
                    record.get("district"),
                    record.get("price_text"),
                    record.get("snippet"),
                    record.get("description"),
                    record.get("phone"),
                    record.get("phone_status") or "none",
                    record.get("contact_uuid"),
                    record.get("link"),
                    record.get("red_text"),
                    record.get("found_by"),
                    record.get("specs_json"),
                    record.get("breadcrumb"),
                    stamp,
                ),
            )
            self._conn.commit()
            row = self._conn.execute(
                "SELECT * FROM listings WHERE job_id=? AND token=?",
                (job_id, record["token"]),
            ).fetchone()
        return dict(row), True

    def update_listing(self, listing_id: int, **fields: Any) -> dict[str, Any]:
        cols = ", ".join(f"{key}=?" for key in fields)
        with self._lock:
            self._conn.execute(
                f"UPDATE listings SET {cols} WHERE id=?", (*fields.values(), listing_id)
            )
            self._conn.commit()
            row = self._conn.execute("SELECT * FROM listings WHERE id=?", (listing_id,)).fetchone()
        return dict(row)

    def pending_phones(self, job_id: int, limit: int = 20) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                """SELECT * FROM listings
                   WHERE job_id=? AND phone_status='pending'
                   ORDER BY id LIMIT ?""",
                (job_id, limit),
            ).fetchall()
        return [dict(row) for row in rows]

    def claim_pending_phone(self, job_id: int) -> dict[str, Any] | None:
        """Atomically take one pending listing for a worker (status → working)."""
        with self._lock:
            row = self._conn.execute(
                """SELECT * FROM listings
                   WHERE job_id=? AND phone_status='pending'
                   ORDER BY id LIMIT 1""",
                (job_id,),
            ).fetchone()
            if not row:
                return None
            self._conn.execute(
                "UPDATE listings SET phone_status='working' WHERE id=? AND phone_status='pending'",
                (row["id"],),
            )
            self._conn.commit()
            claimed = self._conn.execute(
                "SELECT * FROM listings WHERE id=?", (row["id"],)
            ).fetchone()
        return dict(claimed) if claimed else None

    def processed_listing_tokens(self, job_id: int | None = None) -> set[str]:
        """Tokens already finished (across all jobs when job_id is None)."""
        with self._lock:
            if job_id is None:
                rows = self._conn.execute(
                    """SELECT token, link FROM listings
                       WHERE phone_status IN ('done', 'empty', 'skipped')"""
                ).fetchall()
            else:
                rows = self._conn.execute(
                    """SELECT token, link FROM listings
                       WHERE job_id=? AND phone_status IN ('done', 'empty', 'skipped')""",
                    (job_id,),
                ).fetchall()
        tokens: set[str] = set()
        for row in rows:
            tok = str(row["token"] or "").strip()
            if tok:
                tokens.add(tok)
            link = str(row["link"] or "")
            if "/v/" in link:
                tail = link.split("/v/", 1)[1].split("?", 1)[0].split("#", 1)[0].strip("/")
                if tail:
                    tokens.add(tail.rsplit("/", 1)[-1])
        return tokens

    def release_phone_claims(self, job_id: int | None = None) -> int:
        """Put interrupted 'working' rows back to pending."""
        with self._lock:
            if job_id is None:
                cur = self._conn.execute(
                    "UPDATE listings SET phone_status='pending' WHERE phone_status='working'"
                )
            else:
                cur = self._conn.execute(
                    """UPDATE listings SET phone_status='pending'
                       WHERE job_id=? AND phone_status='working'""",
                    (job_id,),
                )
            self._conn.commit()
            return cur.rowcount

    def query_listings(
        self,
        job_id: int | None = None,
        q: str = "",
        sort: str = "created_at",
        direction: str = "desc",
        limit: int = 200,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        allowed = {
            "created_at",
            "title",
            "district",
            "price_text",
            "phone",
            "job_id",
        }
        column = sort if sort in allowed else "created_at"
        order = "ASC" if direction.lower() == "asc" else "DESC"
        sql = "SELECT * FROM listings WHERE 1=1"
        args: list[Any] = []
        if job_id is not None:
            sql += " AND job_id=?"
            args.append(job_id)
        if q.strip():
            like = f"%{q.strip()}%"
            sql += " AND (title LIKE ? OR district LIKE ? OR phone LIKE ? OR snippet LIKE ? OR description LIKE ? OR token LIKE ?)"
            args.extend([like, like, like, like, like, like])
        sql += f" ORDER BY {column} {order}, id DESC LIMIT ? OFFSET ?"
        args.extend([limit, offset])
        with self._lock:
            rows = self._conn.execute(sql, args).fetchall()
        return [dict(row) for row in rows]

    def job_counts(self, job_id: int) -> dict[str, int]:
        with self._lock:
            total = self._conn.execute(
                "SELECT COUNT(*) c FROM listings WHERE job_id=?", (job_id,)
            ).fetchone()["c"]
            details = self._conn.execute(
                "SELECT COUNT(*) c FROM listings WHERE job_id=? AND description IS NOT NULL AND description != ''",
                (job_id,),
            ).fetchone()["c"]
            phones = self._conn.execute(
                "SELECT COUNT(*) c FROM listings WHERE job_id=? AND phone IS NOT NULL AND phone != ''",
                (job_id,),
            ).fetchone()["c"]
        return {"listings": total, "with_description": details, "with_phone": phones}

    def add_account(self, fields: dict[str, Any]) -> dict[str, Any]:
        stamp = now_iso()
        with self._lock:
            self._conn.execute(
                """INSERT INTO accounts(
                    phone, token, proxy, status, daily_cap, views_today, views_day,
                    delay_min, delay_max, created_at
                ) VALUES (?, ?, ?, 'active', ?, 0, ?, ?, ?, ?)
                ON CONFLICT(phone) DO UPDATE SET
                    token=excluded.token, proxy=excluded.proxy, status='active',
                    daily_cap=excluded.daily_cap, delay_min=excluded.delay_min,
                    delay_max=excluded.delay_max, last_error=NULL""",
                (
                    fields["phone"],
                    fields["token"],
                    fields.get("proxy") or None,
                    int(fields.get("daily_cap") or 50),
                    today_key(),
                    float(fields.get("delay_min") or 20),
                    float(fields.get("delay_max") or 40),
                    stamp,
                ),
            )
            self._conn.commit()
            row = self._conn.execute(
                "SELECT * FROM accounts WHERE phone=?", (fields["phone"],)
            ).fetchone()
        return _public_account(row)

    def list_accounts(self) -> list[dict[str, Any]]:
        self._roll_daily_caps()
        with self._lock:
            rows = self._conn.execute("SELECT * FROM accounts ORDER BY id").fetchall()
        return [_public_account(row) for row in rows]

    def account_secrets(self) -> list[dict[str, Any]]:
        self._roll_daily_caps()
        with self._lock:
            rows = self._conn.execute("SELECT * FROM accounts ORDER BY id").fetchall()
        return [dict(row) for row in rows]

    def update_account(self, account_id: int, **fields: Any) -> None:
        if not fields:
            return
        cols = ", ".join(f"{key}=?" for key in fields)
        with self._lock:
            self._conn.execute(
                f"UPDATE accounts SET {cols} WHERE id=?", (*fields.values(), account_id)
            )
            self._conn.commit()

    def delete_account(self, account_id: int) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM accounts WHERE id=?", (account_id,))
            self._conn.commit()

    def add_browser_account(self, fields: dict[str, Any]) -> dict[str, Any]:
        from app.fingerprint import ensure_fingerprint_json
        from app.proxy_util import normalize_proxy_input
        from app.rate_policy import clamp_daily_cap, clamp_phone_delays, DEFAULT_DAILY_CAP

        stamp = now_iso()
        label = (fields.get("label") or "").strip() or "اکانت Chromium"
        lo, hi = clamp_phone_delays(fields.get("delay_min"), fields.get("delay_max"))
        cap = clamp_daily_cap(fields.get("daily_cap"), default=DEFAULT_DAILY_CAP)
        proxy_url = normalize_proxy_input(fields.get("proxy_url"))
        with self._lock:
            cur = self._conn.execute(
                """INSERT INTO browser_accounts(
                    label, phone, status, daily_cap, views_today, views_day,
                    delay_min, delay_max, proxy_url, fingerprint_json, created_at
                ) VALUES (?, NULL, 'needs_login', ?, 0, ?, ?, ?, ?, NULL, ?)""",
                (
                    label,
                    cap,
                    today_key(),
                    lo,
                    hi,
                    proxy_url,
                    stamp,
                ),
            )
            account_id = int(cur.lastrowid)
            fp_json = ensure_fingerprint_json(account_id, None)
            self._conn.execute(
                "UPDATE browser_accounts SET fingerprint_json=? WHERE id=?",
                (fp_json, account_id),
            )
            self._ensure_egress_group(proxy_url)
            self._conn.commit()
            row = self._conn.execute(
                "SELECT * FROM browser_accounts WHERE id=?", (account_id,)
            ).fetchone()
        return public_browser_account(row)

    def list_browser_accounts(self) -> list[dict[str, Any]]:
        self._roll_browser_daily_caps()
        self._roll_egress_daily_caps()
        with self._lock:
            rows = self._conn.execute("SELECT * FROM browser_accounts ORDER BY id").fetchall()
        egress = {item["egress_group"]: item for item in self.list_egress_groups()}
        out: list[dict[str, Any]] = []
        cap_default = int(float(self.setting("egress_daily_cap") or 50))
        for row in rows:
            acc = public_browser_account(row)
            eg = acc.get("egress_group")
            if eg and eg in egress:
                g = egress[eg]
                acc["egress_views_today"] = int(g.get("views_today") or 0)
                acc["egress_daily_cap"] = cap_default
                acc["egress_cooldown_until"] = g.get("captcha_cooldown_until")
                acc["egress_last_error"] = g.get("last_error")
            out.append(acc)
        return out

    def get_browser_account(self, account_id: int, *, internal: bool = False) -> dict[str, Any] | None:
        self._roll_browser_daily_caps()
        self._roll_egress_daily_caps()
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM browser_accounts WHERE id=?", (account_id,)
            ).fetchone()
        if not row:
            return None
        data = dict(row)
        return data if internal else public_browser_account(row)

    def update_browser_account(self, account_id: int, **fields: Any) -> dict[str, Any] | None:
        if not fields:
            return self.get_browser_account(account_id)
        if "proxy_url" in fields:
            from app.proxy_util import normalize_proxy_input

            fields["proxy_url"] = normalize_proxy_input(fields.get("proxy_url"))
        cols = ", ".join(f"{key}=?" for key in fields)
        with self._lock:
            if "proxy_url" in fields:
                self._ensure_egress_group(fields.get("proxy_url"))
            self._conn.execute(
                f"UPDATE browser_accounts SET {cols} WHERE id=?",
                (*fields.values(), account_id),
            )
            self._conn.commit()
            row = self._conn.execute(
                "SELECT * FROM browser_accounts WHERE id=?", (account_id,)
            ).fetchone()
        if not row:
            return None
        return public_browser_account(row)

    def delete_browser_account(self, account_id: int) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM browser_accounts WHERE id=?", (account_id,))
            self._conn.commit()

    def bump_browser_account_view(self, account_id: int) -> None:
        from app.proxy_util import egress_group as egress_key

        day = today_key()
        with self._lock:
            row = self._conn.execute(
                "SELECT proxy_url FROM browser_accounts WHERE id=?", (account_id,)
            ).fetchone()
            if row:
                self._ensure_egress_group(row["proxy_url"])
                eg = egress_key(row["proxy_url"])
                self._conn.execute(
                    """UPDATE egress_groups
                       SET views_today = CASE WHEN views_day=? THEN views_today+1 ELSE 1 END,
                           views_day=?
                       WHERE egress_group=?""",
                    (day, day, eg),
                )
            self._conn.execute(
                """UPDATE browser_accounts
                   SET views_today = CASE WHEN views_day=? THEN views_today+1 ELSE 1 END,
                       views_day=?, last_used_at=?
                   WHERE id=?""",
                (day, day, now_iso(), account_id),
            )
            self._conn.commit()

    def _roll_daily_caps(self) -> None:
        day = today_key()
        with self._lock:
            self._conn.execute(
                """UPDATE accounts
                   SET views_today=0, views_day=?,
                       status=CASE WHEN status='limited' THEN 'active' ELSE status END
                   WHERE views_day IS NULL OR views_day!=?""",
                (day, day),
            )
            self._conn.commit()

    def _roll_browser_daily_caps(self) -> None:
        day = today_key()
        with self._lock:
            self._conn.execute(
                """UPDATE browser_accounts
                   SET views_today=0, views_day=?,
                       captcha_hits_today=CASE WHEN captcha_hits_day=? THEN captcha_hits_today ELSE 0 END,
                       captcha_hits_day=?,
                       status=CASE
                         WHEN status='limited' THEN 'active'
                         WHEN status='benched' AND (captcha_hits_day IS NULL OR captcha_hits_day!=?) THEN 'active'
                         ELSE status
                       END,
                       captcha_cooldown_until=CASE
                         WHEN status='benched' AND (captcha_hits_day IS NULL OR captcha_hits_day!=?) THEN NULL
                         ELSE captcha_cooldown_until
                       END
                   WHERE views_day IS NULL OR views_day!=?""",
                (day, day, day, day, day, day),
            )
            self._conn.commit()

    def _roll_egress_daily_caps(self) -> None:
        day = today_key()
        with self._lock:
            self._conn.execute(
                """UPDATE egress_groups
                   SET views_today=0, views_day=?
                   WHERE views_day IS NULL OR views_day!=?""",
                (day, day),
            )
            self._conn.commit()

    def _ensure_egress_group(self, proxy_url: str | None) -> None:
        from app.proxy_util import egress_group as egress_key

        key = egress_key(proxy_url)
        self._conn.execute(
            """INSERT INTO egress_groups(egress_group, views_today, views_day)
               VALUES (?, 0, ?) ON CONFLICT(egress_group) DO NOTHING""",
            (key, today_key()),
        )

    def get_egress_group(self, egress_group_key: str) -> dict[str, Any] | None:
        self._roll_egress_daily_caps()
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM egress_groups WHERE egress_group=?", (egress_group_key,)
            ).fetchone()
        return dict(row) if row else None

    def list_egress_groups(self) -> list[dict[str, Any]]:
        self._roll_egress_daily_caps()
        with self._lock:
            rows = self._conn.execute("SELECT * FROM egress_groups ORDER BY egress_group").fetchall()
        return [dict(row) for row in rows]

    def pause_egress_group(
        self,
        egress_group_key: str,
        *,
        until_iso: str,
        last_error: str | None = None,
    ) -> None:
        with self._lock:
            self._conn.execute(
                """INSERT INTO egress_groups(egress_group, views_today, views_day)
                   VALUES (?, 0, ?) ON CONFLICT(egress_group) DO NOTHING""",
                (egress_group_key, today_key()),
            )
            self._conn.execute(
                """UPDATE egress_groups
                   SET captcha_cooldown_until=?, last_error=?
                   WHERE egress_group=?""",
                (until_iso, last_error, egress_group_key),
            )
            self._conn.commit()

    def clear_egress_group_captcha(self, egress_group_key: str) -> None:
        with self._lock:
            self._conn.execute(
                """UPDATE egress_groups
                   SET captcha_cooldown_until=NULL, last_error=NULL
                   WHERE egress_group=?""",
                (egress_group_key,),
            )
            self._conn.commit()

    def count_reveal_events_for_egress(
        self, egress_group_key: str, window_sec: int, *, kind: str = "reveal"
    ) -> int:
        from datetime import timedelta

        cutoff = (datetime.now(TEHRAN) - timedelta(seconds=max(1, int(window_sec)))).isoformat(
            timespec="seconds"
        )
        with self._lock:
            row = self._conn.execute(
                """SELECT COUNT(*) c FROM reveal_events
                   WHERE egress_group=? AND kind=? AND created_at>=?""",
                (egress_group_key, kind, cutoff),
            ).fetchone()
        return int(row["c"] or 0)

    def oldest_reveal_in_window_egress(
        self, egress_group_key: str, window_sec: int, *, kind: str = "reveal"
    ) -> str | None:
        from datetime import timedelta

        cutoff = (datetime.now(TEHRAN) - timedelta(seconds=max(1, int(window_sec)))).isoformat(
            timespec="seconds"
        )
        with self._lock:
            row = self._conn.execute(
                """SELECT created_at FROM reveal_events
                   WHERE egress_group=? AND kind=? AND created_at>=?
                   ORDER BY created_at ASC LIMIT 1""",
                (egress_group_key, kind, cutoff),
            ).fetchone()
        return str(row["created_at"]) if row else None

    def oldest_reveal_in_window(
        self, account_id: int, window_sec: int, *, kind: str = "reveal"
    ) -> str | None:
        from datetime import timedelta

        cutoff = (datetime.now(TEHRAN) - timedelta(seconds=max(1, int(window_sec)))).isoformat(
            timespec="seconds"
        )
        with self._lock:
            row = self._conn.execute(
                """SELECT created_at FROM reveal_events
                   WHERE account_id=? AND kind=? AND created_at>=?
                   ORDER BY created_at ASC LIMIT 1""",
                (account_id, kind, cutoff),
            ).fetchone()
        return str(row["created_at"]) if row else None

    def count_reveal_events(self, account_id: int, window_sec: int, *, kind: str = "reveal") -> int:
        from datetime import timedelta

        cutoff = (datetime.now(TEHRAN) - timedelta(seconds=max(1, int(window_sec)))).isoformat(
            timespec="seconds"
        )
        with self._lock:
            row = self._conn.execute(
                """SELECT COUNT(*) c FROM reveal_events
                   WHERE account_id=? AND kind=? AND created_at>=?""",
                (account_id, kind, cutoff),
            ).fetchone()
        return int(row["c"] or 0)

    def last_reveal_event_at(self, account_id: int, *, kind: str = "reveal") -> str | None:
        with self._lock:
            row = self._conn.execute(
                """SELECT created_at FROM reveal_events
                   WHERE account_id=? AND kind=?
                   ORDER BY id DESC LIMIT 1""",
                (account_id, kind),
            ).fetchone()
        return str(row["created_at"]) if row else None

    def record_reveal_event(
        self,
        account_id: int,
        *,
        kind: str = "reveal",
        job_id: int | None = None,
        token: str | None = None,
        seconds_since_prev: float | None = None,
        egress_group_key: str | None = None,
    ) -> dict[str, Any]:
        stamp = now_iso()
        if egress_group_key is None:
            from app.proxy_util import egress_group as egress_key

            with self._lock:
                prow = self._conn.execute(
                    "SELECT proxy_url FROM browser_accounts WHERE id=?", (account_id,)
                ).fetchone()
            egress_group_key = egress_key(prow["proxy_url"] if prow else None)
        with self._lock:
            prev = self._conn.execute(
                """SELECT created_at FROM reveal_events
                   WHERE account_id=? AND kind='reveal'
                   ORDER BY id DESC LIMIT 1""",
                (account_id,),
            ).fetchone()
            gap = seconds_since_prev
            if gap is None and prev and kind == "reveal":
                try:
                    prev_dt = datetime.fromisoformat(prev["created_at"]).astimezone(TEHRAN)
                    now_dt = datetime.fromisoformat(stamp).astimezone(TEHRAN)
                    gap = (now_dt - prev_dt).total_seconds()
                except ValueError:
                    gap = None
            cur = self._conn.execute(
                """INSERT INTO reveal_events(
                    kind, account_id, job_id, token, seconds_since_prev, egress_group, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (kind, account_id, job_id, token, gap, egress_group_key, stamp),
            )
            self._conn.commit()
            row = self._conn.execute(
                "SELECT * FROM reveal_events WHERE id=?", (cur.lastrowid,)
            ).fetchone()
        return dict(row)

    def list_reveal_events(
        self,
        *,
        account_id: int | None = None,
        egress_group: str | None = None,
        kind: str | None = None,
        limit: int = 200,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        sql = "SELECT * FROM reveal_events WHERE 1=1"
        args: list[Any] = []
        if account_id is not None:
            sql += " AND account_id=?"
            args.append(account_id)
        if egress_group:
            sql += " AND egress_group=?"
            args.append(egress_group)
        if kind:
            sql += " AND kind=?"
            args.append(kind)
        sql += " ORDER BY id DESC LIMIT ? OFFSET ?"
        args.extend([max(1, min(limit, 2000)), max(0, offset)])
        with self._lock:
            rows = self._conn.execute(sql, args).fetchall()
        return [dict(row) for row in rows]


def _job(row: sqlite3.Row) -> dict[str, Any]:
    data = dict(row)
    data["keywords"] = json.loads(data.pop("keywords") or "[]")
    data["title_filter"] = json.loads(data.pop("title_filter") or "[]")
    data["desc_filter"] = json.loads(data.pop("desc_filter") or "[]")
    raw = data.pop("pagination_json")
    data["pagination"] = json.loads(raw) if raw else None
    data["fetch_details"] = bool(data["fetch_details"])
    data["fetch_phones"] = bool(data["fetch_phones"])
    data["loop"] = bool(data.get("loop") or 0)
    data["source_url"] = data.get("source_url") or None
    data["query_done"] = bool(data["query_done"])
    return data


def public_browser_account(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    from app.fingerprint import parse_fingerprint
    from app.proxy_util import egress_group as egress_key
    from app.proxy_util import egress_group_label, public_proxy_fields

    data = dict(row)
    proxy_raw = data.get("proxy_url")
    extra = public_proxy_fields(proxy_raw if isinstance(proxy_raw, str) else None)
    data.update(extra)
    data.pop("proxy_url", None)
    if proxy_raw and isinstance(proxy_raw, str) and str(proxy_raw).strip():
        data["proxy_url_masked"] = extra.get("proxy_url")
    fp = parse_fingerprint(data.get("fingerprint_json") if isinstance(data.get("fingerprint_json"), str) else None)
    if fp:
        data["fingerprint"] = {
            "profile_name": fp.get("profile_name"),
            "user_agent_preview": (fp.get("user_agent") or "")[:72] + "…",
            "mobile": fp.get("mobile"),
            "viewport": fp.get("viewport"),
        }
    eg = data.get("egress_group") or egress_key(proxy_raw if isinstance(proxy_raw, str) else None)
    data["egress_group"] = eg
    data["egress_label"] = data.get("egress_label") or egress_group_label(
        proxy_raw if isinstance(proxy_raw, str) else None
    )
    return data


def _public_account(row: sqlite3.Row) -> dict[str, Any]:
    data = dict(row)
    token = data.pop("token") or ""
    data["token_preview"] = (token[:4] + "…") if token else ""
    data["has_token"] = bool(token)
    return data
