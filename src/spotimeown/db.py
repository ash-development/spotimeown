"""SQLite job state and API response cache. Safe to share across worker threads."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path

from .models import Status

SCHEMA = """
CREATE TABLE IF NOT EXISTS batches (
    id INTEGER PRIMARY KEY,
    created_at REAL NOT NULL,
    source TEXT
);
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY,
    batch_id INTEGER NOT NULL REFERENCES batches(id),
    spotify_id TEXT NOT NULL,
    spotify_url TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'queued',
    stage TEXT,
    title TEXT,
    artist TEXT,
    isrc TEXT,
    score INTEGER,
    source_url TEXT,
    reason TEXT,
    path TEXT,
    meta TEXT,
    candidates TEXT,
    attempts INTEGER NOT NULL DEFAULT 0,
    updated_at REAL,
    query TEXT,
    source_file TEXT,
    UNIQUE (batch_id, spotify_id)
);
CREATE INDEX IF NOT EXISTS jobs_status ON jobs(status);
CREATE INDEX IF NOT EXISTS jobs_isrc ON jobs(isrc);
CREATE TABLE IF NOT EXISTS ignored (
    batch_id INTEGER NOT NULL,
    text TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS library (
    isrc TEXT PRIMARY KEY,
    path TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS cache (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    fetched_at REAL NOT NULL
);
"""

JOB_COLUMNS = (
    "id", "batch_id", "spotify_id", "spotify_url", "status", "stage", "title", "artist",
    "isrc", "score", "source_url", "reason", "path", "meta", "candidates", "attempts", "updated_at", "query",
    "source_file",
)


class DB:
    def __init__(self, path: Path | str):
        self.path = str(path)
        self._lock = threading.RLock()
        self.conn = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.executescript(SCHEMA)
        cols = {r["name"] for r in self.conn.execute("PRAGMA table_info(jobs)")}
        if "query" not in cols:  # databases from before song-name search
            self.conn.execute("ALTER TABLE jobs ADD COLUMN query TEXT")
        if "source_file" not in cols:  # databases from before the inbox folder
            self.conn.execute("ALTER TABLE jobs ADD COLUMN source_file TEXT")

    def _q(self, sql: str, args=()) -> list[sqlite3.Row]:
        with self._lock:
            return self.conn.execute(sql, args).fetchall()

    # --- batches -----------------------------------------------------------

    def create_batch(self, tracks: list[tuple], ignored: list[str], source: str = "") -> int:
        """Queue one job per (track_id, url[, query[, source_file]]). Duplicate track IDs are dropped here."""
        with self._lock:
            self.conn.execute("BEGIN")
            cur = self.conn.execute(
                "INSERT INTO batches (created_at, source) VALUES (?, ?)", (time.time(), source)
            )
            batch_id = cur.lastrowid
            self.conn.executemany(
                "INSERT OR IGNORE INTO jobs (batch_id, spotify_id, spotify_url, query, source_file, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                [(batch_id, t[0], t[1], t[2] if len(t) > 2 else None, t[3] if len(t) > 3 else None, time.time())
                 for t in tracks],
            )
            self.conn.executemany(
                "INSERT INTO ignored (batch_id, text) VALUES (?, ?)", [(batch_id, t) for t in ignored]
            )
            self.conn.execute("COMMIT")
            return batch_id

    def batches(self) -> list[dict]:
        rows = self._q(
            """SELECT b.id, b.created_at, b.source, COUNT(j.id) AS total,
                      SUM(j.status IN ('queued','running')) AS pending
               FROM batches b LEFT JOIN jobs j ON j.batch_id = b.id
               GROUP BY b.id ORDER BY b.id DESC"""
        )
        return [dict(r) for r in rows]

    def latest_batch(self) -> int | None:
        rows = self._q("SELECT MAX(id) AS id FROM batches")
        return rows[0]["id"] if rows else None

    def ignored(self, batch_id: int) -> list[str]:
        return [r["text"] for r in self._q("SELECT text FROM ignored WHERE batch_id = ?", (batch_id,))]

    # --- jobs --------------------------------------------------------------

    def reset_interrupted(self) -> int:
        """Jobs left 'running' by a crash or closed laptop go back to the queue."""
        with self._lock:
            cur = self.conn.execute(
                "UPDATE jobs SET status = 'queued', stage = NULL WHERE status = 'running'"
            )
            return cur.rowcount

    def claim_next(self, batch_id: int | None = None) -> dict | None:
        with self._lock:
            sql = "SELECT id FROM jobs WHERE status = 'queued'"
            args: tuple = ()
            if batch_id is not None:
                sql += " AND batch_id = ?"
                args = (batch_id,)
            row = self.conn.execute(sql + " ORDER BY id LIMIT 1", args).fetchone()
            if not row:
                return None
            self.conn.execute(
                "UPDATE jobs SET status = 'running', attempts = attempts + 1, updated_at = ? WHERE id = ?",
                (time.time(), row["id"]),
            )
            return self.job(row["id"])

    def job(self, job_id: int) -> dict | None:
        rows = self._q("SELECT * FROM jobs WHERE id = ?", (job_id,))
        return _decode(rows[0]) if rows else None

    def jobs(self, batch_id: int | None = None, status: str | None = None) -> list[dict]:
        sql, args = "SELECT * FROM jobs WHERE 1=1", []
        if batch_id is not None:
            sql += " AND batch_id = ?"
            args.append(batch_id)
        if status is not None:
            sql += " AND status = ?"
            args.append(status)
        return [_decode(r) for r in self._q(sql + " ORDER BY id", args)]

    def update_job(self, job_id: int, **fields) -> None:
        for key in ("meta", "candidates"):
            if key in fields and not isinstance(fields[key], (str, type(None))):
                fields[key] = json.dumps(fields[key])
        fields["updated_at"] = time.time()
        bad = set(fields) - set(JOB_COLUMNS)
        if bad:
            raise ValueError(f"unknown job fields: {bad}")
        sets = ", ".join(f"{k} = ?" for k in fields)
        with self._lock:
            self.conn.execute(f"UPDATE jobs SET {sets} WHERE id = ?", (*fields.values(), job_id))

    def requeue(self, job_id: int) -> None:
        self.update_job(job_id, status=Status.QUEUED, stage=None, reason=None)

    def claim_isrc(self, job: dict, isrc: str) -> int | None:
        """Record this job's ISRC. Returns the id of an earlier job in the batch with the same ISRC."""
        with self._lock:
            row = self.conn.execute(
                "SELECT id FROM jobs WHERE batch_id = ? AND isrc = ? AND id != ? ORDER BY id LIMIT 1",
                (job["batch_id"], isrc, job["id"]),
            ).fetchone()
            self.conn.execute("UPDATE jobs SET isrc = ? WHERE id = ?", (isrc, job["id"]))
            return row["id"] if row and row["id"] < job["id"] else None

    # --- library index -----------------------------------------------------

    def library_path(self, isrc: str) -> str | None:
        rows = self._q("SELECT path FROM library WHERE isrc = ?", (isrc,))
        if rows and Path(rows[0]["path"]).exists():
            return rows[0]["path"]
        return None

    def library_paths(self) -> set[str]:
        return {r["path"] for r in self._q("SELECT path FROM library")}

    def add_to_library(self, isrc: str, path: str) -> None:
        with self._lock:
            self.conn.execute("INSERT OR REPLACE INTO library (isrc, path) VALUES (?, ?)", (isrc, path))

    # --- API cache ---------------------------------------------------------

    def cache_get(self, key: str, max_age: float | None = None):
        rows = self._q("SELECT value, fetched_at FROM cache WHERE key = ?", (key,))
        if not rows:
            return None
        if max_age is not None and time.time() - rows[0]["fetched_at"] > max_age:
            return None
        return json.loads(rows[0]["value"])

    def cache_set(self, key: str, value) -> None:
        with self._lock:
            self.conn.execute(
                "INSERT OR REPLACE INTO cache (key, value, fetched_at) VALUES (?, ?, ?)",
                (key, json.dumps(value), time.time()),
            )

    def cached(self, key: str, fetch, max_age: float | None = None):
        hit = self.cache_get(key, max_age)
        if hit is not None:
            return hit
        value = fetch()
        if value is not None:
            self.cache_set(key, value)
        return value


def _decode(row: sqlite3.Row) -> dict:
    d = dict(row)
    for key in ("meta", "candidates"):
        if d.get(key):
            d[key] = json.loads(d[key])
    return d
