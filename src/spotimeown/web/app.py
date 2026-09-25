"""Local web UI: paste box, live progress per track, review screen."""

from __future__ import annotations

import logging
import subprocess
import sys
import threading
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse
from pydantic import BaseModel

from .. import report
from ..config import Config
from ..db import DB
from ..links import extract_links
from ..models import Status
from ..pipeline import Pipeline
from ..runner import Runner, create_batch

log = logging.getLogger(__name__)
INDEX = Path(__file__).with_name("index.html")


class Paste(BaseModel):
    text: str


class UseUrl(BaseModel):
    url: str


class Worker:
    """Background thread that drains the queue whenever there is work."""

    def __init__(self, pipe: Pipeline):
        self.pipe = pipe
        self.wake = threading.Event()
        self.busy = False
        threading.Thread(target=self._loop, daemon=True, name="worker").start()
        self.wake.set()  # resume anything left over from last time

    def _loop(self) -> None:
        while True:
            self.wake.wait()
            self.wake.clear()
            self.busy = True
            try:
                Runner(self.pipe).run()
            except Exception:
                log.exception("runner crashed")
            finally:
                self.busy = False


def create_app(cfg: Config, db: DB, pipe: Pipeline) -> FastAPI:
    app = FastAPI(title="spotimeown")
    worker = Worker(pipe)
    lock = threading.Lock()  # review actions touch files; one at a time

    def job_or_404(job_id: int) -> dict:
        job = db.job(job_id)
        if not job:
            raise HTTPException(404, "no such job")
        return job

    @app.get("/", response_class=HTMLResponse)
    def index():
        return INDEX.read_text()

    @app.get("/api/status")
    def status():
        return {"busy": worker.busy, "format": cfg.format, "library": str(cfg.library.resolve())}

    @app.get("/api/batches")
    def batches():
        return db.batches()

    @app.post("/api/batches")
    def new_batch(body: Paste):
        extracted = extract_links(body.text)
        if not extracted:
            raise HTTPException(400, "no Spotify links or song names found")
        batch_id = create_batch(pipe, extracted, source="web")
        worker.wake.set()
        return {"id": batch_id, "tracks": len(db.jobs(batch_id)), "ignored": db.ignored(batch_id)}

    @app.get("/api/batches/{batch_id}")
    def batch(batch_id: int):
        jobs = [_slim(j) for j in db.jobs(batch_id)]
        return {"id": batch_id, "jobs": jobs, "ignored": db.ignored(batch_id), "summary": report.summary(db, batch_id)}

    @app.get("/api/batches/{batch_id}/report.csv", response_class=PlainTextResponse)
    def batch_report(batch_id: int):
        return PlainTextResponse(
            report.to_csv(db, batch_id),
            media_type="text/csv",
            headers={"Content-Disposition": f'attachment; filename="batch-{batch_id}.csv"'},
        )

    @app.get("/api/review")
    def review():
        return db.jobs(status=Status.REVIEW)

    @app.get("/api/jobs/{job_id}")
    def job(job_id: int):
        return job_or_404(job_id)

    def library_file(job_id: int) -> Path:
        """The job's file, only if it exists inside the library or review folder."""
        path = job_or_404(job_id).get("path")
        if not path or not Path(path).exists():
            raise HTTPException(404, "no file")
        p = Path(path).resolve()
        roots = (cfg.library.resolve(), cfg.review.resolve())
        if not any(r == p or r in p.parents for r in roots):
            raise HTTPException(403, "outside library")
        return p

    @app.get("/api/jobs/{job_id}/audio")
    def audio(job_id: int):
        return FileResponse(library_file(job_id))

    @app.post("/api/jobs/{job_id}/reveal")
    def reveal(job_id: int):
        """Open the song's folder with the file selected, on the machine running the server."""
        p = library_file(job_id)
        if sys.platform == "darwin":
            cmd = ["open", "-R", str(p)]
        elif sys.platform == "win32":
            cmd = ["explorer", f"/select,{p}"]
        else:
            cmd = ["xdg-open", str(p.parent)]
        subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return {"ok": True}

    @app.post("/api/jobs/{job_id}/approve")
    def approve(job_id: int):
        with lock:
            return {"path": str(pipe.approve(job_or_404(job_id)))}

    @app.post("/api/jobs/{job_id}/reject")
    def reject(job_id: int):
        with lock:
            pipe.reject(job_or_404(job_id))
        return {"ok": True}

    @app.post("/api/jobs/{job_id}/use")
    def use(job_id: int, body: UseUrl):
        with lock:
            try:
                return {"status": pipe.override(job_or_404(job_id), body.url)}
            except Exception as e:
                raise HTTPException(400, f"{type(e).__name__}: {e}") from e

    @app.post("/api/jobs/{job_id}/retry")
    def retry(job_id: int):
        db.requeue(job_or_404(job_id)["id"])
        worker.wake.set()
        return {"ok": True}

    return app


def _slim(j: dict) -> dict:
    meta = j.get("meta") or {}
    return {
        k: j[k] for k in ("id", "spotify_url", "status", "stage", "title", "artist", "score", "source_url", "reason", "path", "query")
    } | {"cover": meta.get("cover_url"), "album": meta.get("album")}
