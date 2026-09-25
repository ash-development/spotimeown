"""Batch report: one CSV row per link. Paste it back in to retry only the failed rows."""

from __future__ import annotations

import csv
import io
from collections import Counter
from pathlib import Path

from .db import DB

COLUMNS = ["spotify_url", "title", "artist", "status", "confidence", "source_url", "reason", "path", "searched_for"]


def rows(db: DB, batch_id: int) -> list[dict]:
    out = []
    for j in db.jobs(batch_id):
        out.append({
            "spotify_url": j["spotify_url"],
            "title": j["title"] or "",
            "artist": j["artist"] or "",
            "status": j["status"],
            "confidence": "" if j["score"] is None else j["score"],
            "source_url": j["source_url"] or "",
            "reason": j["reason"] or "",
            "path": j["path"] or "",
            "searched_for": j.get("query") or "",
        })
    for text in db.ignored(batch_id):
        out.append({**dict.fromkeys(COLUMNS, ""), "spotify_url": text, "status": "ignored",
                    "reason": "no Spotify link or confident song match"})
    return out


def to_csv(db: DB, batch_id: int) -> str:
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=COLUMNS)
    w.writeheader()
    w.writerows(rows(db, batch_id))
    return buf.getvalue()


def write(db: DB, batch_id: int, data_dir: Path) -> Path:
    path = data_dir / "reports" / f"batch-{batch_id}.csv"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(to_csv(db, batch_id))
    return path


def summary(db: DB, batch_id: int) -> Counter:
    c = Counter(j["status"] for j in db.jobs(batch_id))
    ignored = len(db.ignored(batch_id))
    if ignored:
        c["ignored"] = ignored
    return c
