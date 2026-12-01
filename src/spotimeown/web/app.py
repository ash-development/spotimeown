"""Web UI: paste box, live progress per track, review screen, downloads for staff."""

from __future__ import annotations

import logging
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from pathlib import Path
from urllib.parse import parse_qs

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse
from pydantic import BaseModel
from starlette.background import BackgroundTask

from .. import inbox, report
from ..config import Config
from ..db import DB
from ..links import extract_links
from ..models import Status, TrackMeta
from ..naming import safe
from ..pipeline import Pipeline
from ..runner import Runner, create_batch
from . import auth

log = logging.getLogger(__name__)
INDEX = Path(__file__).with_name("index.html")


class Paste(BaseModel):
    text: str
    podcasts: bool = True


class UseUrl(BaseModel):
    url: str


class Worker:
    """Background thread that drains the queue whenever there is work."""

    INBOX_POLL_S = 20

    def __init__(self, pipe: Pipeline):
        self.pipe = pipe
        self.wake = threading.Event()
        self.busy = False
        self.inbox_lock = threading.Lock()
        threading.Thread(target=self._loop, daemon=True, name="worker").start()
        threading.Thread(target=self._watch_inbox, daemon=True, name="inbox").start()
        self.wake.set()  # resume anything left over from last time

    def check_inbox(self) -> int | None:
        """Queue new inbox files. Returns the new batch id, if any."""
        with self.inbox_lock:
            batch_id = inbox.import_inbox(self.pipe)
        if batch_id is not None:
            self.wake.set()
        return batch_id

    def _watch_inbox(self) -> None:
        while True:
            try:
                self.check_inbox()
            except Exception:
                log.exception("inbox check failed")
            time.sleep(self.INBOX_POLL_S)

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
    secret = auth.load_secret(cfg.data)

    @app.middleware("http")
    async def require_login(request: Request, call_next):
        path = request.url.path
        if path == "/login":
            return await call_next(request)
        if not cfg.web_password:
            # No password: only this computer may use the site.
            if auth.is_local(request):
                return await call_next(request)
            return PlainTextResponse("Set SPOTIMEOWN_PASSWORD in .env to let other people use spotimeown.", 403)
        if auth.token_ok(secret, request.cookies.get(auth.COOKIE)):
            return await call_next(request)
        if path.startswith("/api/"):
            return JSONResponse({"detail": "log in first"}, 401)
        return RedirectResponse("/login", 303)

    @app.get("/login", response_class=HTMLResponse)
    def login_page():
        return auth.LOGIN_PAGE.replace("{error}", "")

    @app.post("/login")
    async def login(request: Request):
        form = parse_qs((await request.body()).decode())
        if not cfg.web_password or not auth.password_ok((form.get("password") or [""])[0], cfg.web_password):
            time.sleep(1)  # slow down guessing
            return HTMLResponse(auth.LOGIN_PAGE.replace("{error}", '<div class="err">Wrong password.</div>'), 401)
        resp = RedirectResponse("/", 303)
        resp.set_cookie(
            auth.COOKIE, auth.make_token(secret), max_age=auth.SESSION_DAYS * 86400, httponly=True,
            samesite="lax", secure=request.headers.get("x-forwarded-proto") == "https",
        )
        return resp

    def job_or_404(job_id: int) -> dict:
        job = db.job(job_id)
        if not job:
            raise HTTPException(404, "no such job")
        return job

    @app.get("/", response_class=HTMLResponse)
    def index():
        return INDEX.read_text()

    @app.get("/api/status")
    def status(request: Request):
        local = auth.is_local(request)
        return {"busy": worker.busy, "format": cfg.format, "local": local, "batches": len(db.batches()),
                "library": str(cfg.library.resolve()) if local else "",
                "inbox": str(cfg.inbox.resolve()) if local else ""}

    @app.post("/api/inbox")
    def check_inbox():
        batch_id = worker.check_inbox()
        if batch_id is None:
            return {"id": None, "tracks": 0, "ignored": []}
        return {"id": batch_id, "tracks": len(db.jobs(batch_id)), "ignored": db.ignored(batch_id)}

    @app.post("/api/inbox/open")
    def open_inbox(request: Request):
        if not auth.is_local(request):
            raise HTTPException(403, "only works on the computer running spotimeown")
        cfg.inbox.mkdir(parents=True, exist_ok=True)
        opener = {"darwin": "open", "win32": "explorer"}.get(sys.platform, "xdg-open")
        subprocess.Popen([opener, str(cfg.inbox.resolve())], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return {"ok": True}

    @app.get("/api/batches")
    def batches():
        return db.batches()

    @app.post("/api/batches")
    def new_batch(body: Paste):
        extracted = extract_links(body.text)
        if not extracted:
            raise HTTPException(400, "no Spotify links or song names found")
        batch_id = create_batch(pipe, extracted, source="web", podcasts=body.podcasts)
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

    @app.get("/api/jobs/{job_id}/download")
    def download(job_id: int):
        p = library_file(job_id)
        return FileResponse(p, filename=download_name(job_or_404(job_id), p))

    @app.get("/api/batches/{batch_id}/download.zip")
    def download_batch(batch_id: int):
        """Every saved track in the batch (verified or already in the library) as one zip."""
        files = []
        for j in db.jobs(batch_id):
            if j["status"] in (Status.VERIFIED, Status.ALREADY) and j.get("path"):
                try:
                    files.append((library_file(j["id"]), download_name(j, Path(j["path"]))))
                except HTTPException:
                    continue
        if not files:
            raise HTTPException(404, "no saved tracks in this batch yet")
        tmp = tempfile.NamedTemporaryFile(suffix=".zip", delete=False, dir=cfg.work_dir)
        used: set[str] = set()
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_STORED) as z:  # audio is already compressed
            for path, name in files:
                stem, ext = name.rsplit(".", 1)
                n, final = 2, name
                while final.lower() in used:
                    final, n = f"{stem} ({n}).{ext}", n + 1
                used.add(final.lower())
                z.write(path, final)
        tmp.close()
        return FileResponse(tmp.name, filename=f"spotimeown-batch-{batch_id}.zip",
                            background=BackgroundTask(Path(tmp.name).unlink, missing_ok=True))

    @app.post("/api/jobs/{job_id}/reveal")
    def reveal(job_id: int, request: Request):
        """Open the song's folder with the file selected, on the machine running the server."""
        if not auth.is_local(request):
            raise HTTPException(403, "Open folder only works on the computer running spotimeown")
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


def download_name(job: dict, path: Path) -> str:
    """"Artist - Title.mp3": readable for whoever uploads it to NexGen."""
    meta = job.get("meta")
    if meta:
        m = TrackMeta.from_dict(meta)
        return f"{safe(', '.join(m.artists))} - {safe(m.title)}{path.suffix}"
    return path.name


def _slim(j: dict) -> dict:
    meta = j.get("meta") or {}
    return {
        k: j[k] for k in ("id", "spotify_url", "status", "stage", "title", "artist", "score", "source_url", "reason", "path", "query")
    } | {"cover": meta.get("cover_url"), "album": meta.get("album"), "has_meta": bool(meta),
          "from_inbox": bool(j.get("source_file"))}
